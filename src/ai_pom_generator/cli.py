import os
import re
import json
import argparse
import ollama
import glob
from playwright.sync_api import sync_playwright

MODEL_NAME = "qwen3.5:4b"

DEFAULT_SPEC_TEMPLATE = """# Portal Generation Spec

## Base Configuration
- **Base URL:** https://www.saucedemo.com

## Page: LoginPage
- **Feature File:** login.feature
- **Capture Before Navigation:** true

### Navigation Directions
1. fill:Username:standard_user
2. fill:Password:secret_sauce
3. click:Login
"""

def parse_spec_markdown(md_path: str) -> dict:
    """Extracts Base URL and an ordered list of page configurations from a Markdown spec file."""
    if not os.path.exists(md_path):
        raise FileNotFoundError(f"Spec file not found: {md_path}")

    with open(md_path, "r", encoding="utf-8") as f:
        content = f.read()

    base_url_match = re.search(r"\*\*Base URL:\*\*\s*(.+)", content, re.IGNORECASE)
    if not base_url_match:
        raise ValueError(f"'{md_path}' must specify **Base URL:** under ## Base Configuration.")
    base_url = base_url_match.group(1).strip()

    # Split content by '## Page: <ClassName>' headings
    page_blocks = re.split(r"(?=^##\s*Page:\s*)", content, flags=re.MULTILINE | re.IGNORECASE)
    pages = []

    for block in page_blocks:
        header_match = re.match(r"^##\s*Page:\s*(\S+)", block.strip(), re.IGNORECASE)
        if not header_match:
            continue

        page_class = header_match.group(1).strip()

        feature_match = re.search(r"\*\*Feature File:\*\*\s*(.+)", block, re.IGNORECASE)
        feature_file = feature_match.group(1).strip() if feature_match else f"{page_class.lower()}.feature"

        capture_before_match = re.search(r"\*\*Capture Before Navigation:\*\*\s*(.+)", block, re.IGNORECASE)
        capture_before = (
            capture_before_match.group(1).strip().lower() == "true"
            if capture_before_match else True
        )

        nav_directions = []
        nav_section = re.search(
            r"###\s*Navigation Directions\s*\n(.*?)(?=\n##|\Z)",
            block,
            re.DOTALL | re.IGNORECASE
        )
        if nav_section:
            for line in nav_section.group(1).strip().splitlines():
                cleaned = re.sub(r"^\s*(?:[-*]|\d+\.)\s*", "", line).strip()
                if cleaned and not cleaned.startswith("<!--"):
                    nav_directions.append(cleaned)

        pages.append({
            "page_class": page_class,
            "feature_file": feature_file,
            "capture_before": capture_before,
            "nav_directions": nav_directions
        })

    if not pages:
        raise ValueError(f"No '## Page: <ClassName>' sections found in '{md_path}'.")

    return {"base_url": base_url, "pages": pages}

def _extract_dom_elements(page) -> list[dict]:
    """Extracts and deduplicates visible, enabled interactive elements from the active Playwright page."""
    return page.evaluate("""() => {
        const selectors = [
            'a[href]', 'button', 'input:not([type="hidden"])', 
            'select', 'textarea', '[role="button"]', 
            '[role="link"]', '[role="checkbox"]', '[role="tab"]'
        ].join(', ');

        const rawElements = Array.from(document.querySelectorAll(selectors))
            .filter(el => {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                return (
                    rect.width > 0 && 
                    rect.height > 0 && 
                    style.visibility !== 'hidden' && 
                    style.display !== 'none' && 
                    !el.disabled
                );
            })
            .map(el => {
                const tag = el.tagName.toLowerCase();
                const cleanClass = (typeof el.className === 'string' ? el.className.trim() : '')
                    .split(/\\s+/).filter(Boolean).join('.');
                const parent = el.parentElement;
                const parentTag = parent ? parent.tagName.toLowerCase() : '';
                const parentClass = parent && typeof parent.className === 'string'
                    ? parent.className.trim().split(/\\s+/).filter(Boolean).join('.')
                    : '';
                
                const signature = `${parentTag}.${parentClass}>${tag}.${cleanClass}[type=${el.getAttribute('type') || ''}]`;

                return {
                    tag,
                    type: el.getAttribute('type') || '',
                    id: el.id || '',
                    name: el.getAttribute('name') || '',
                    className: typeof el.className === 'string' ? el.className.trim() : '',
                    label: el.labels?.[0]?.innerText?.trim() || '',
                    placeholder: el.getAttribute('placeholder') || '',
                    ariaLabel: el.getAttribute('aria-label') || '',
                    role: el.getAttribute('role') || '',
                    text: el.innerText ? el.innerText.trim().substring(0, 50) : '',
                    dataTestId: el.getAttribute('data-testid') || el.getAttribute('data-test') || '',
                    signature
                };
            });

        const groups = {};
        for (const item of rawElements) {
            if (!groups[item.signature]) groups[item.signature] = [];
            groups[item.signature].push(item);
        }

        const finalElements = [];
        for (const [sig, items] of Object.entries(groups)) {
            if (items.length > 2) {
                const sample = items[0];
                const classSelector = sample.className 
                    ? `[contains(@class, '${sample.className.split(/\\s+/)[0]}')]` 
                    : '';
                
                const parameterizedXpath = sample.text
                    ? `//${sample.tag}${classSelector}[normalize-space()='{runtime_value}']`
                    : `//${sample.tag}${classSelector}[@data-test='{runtime_value}' or @id='{runtime_value}']`;

                finalElements.push({
                    isRepeatingGroup: true,
                    matchCount: items.length,
                    tag: sample.tag,
                    parameterizedXpath: parameterizedXpath,
                    sampleValues: items.slice(0, 3).map(i => i.text || i.dataTestId || i.id)
                });
            } else {
                for (const item of items) {
                    const { signature, className, ...cleanItem } = item;
                    finalElements.push(cleanItem);
                }
            }
        }
        return finalElements;
    }""")

def _run_directions(page, directions: list[str]):
    """Executes navigation commands sequentially on the active Playwright page."""
    for step in directions:
        parts = step.split(":", 2)
        action = parts[0].strip().lower()
        if action == "click":
            page.get_by_text(parts[1].strip()).first.click()
        elif action == "fill":
            page.get_by_label(parts[1].strip()).fill(parts[2].strip())
        elif action == "goto":
            page.goto(parts[1].strip())
        page.wait_for_load_state("networkidle")

def capture_multiple_pages(base_url: str, pages_config: list[dict]) -> list[dict]:
    """Walks through multiple pages in a single browser session and captures elements for each."""
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(base_url, wait_until="networkidle")

        for cfg in pages_config:
            print(f"   -> Processing {cfg['page_class']} (URL: {page.url})...")
            if cfg["capture_before"]:
                elements = _extract_dom_elements(page)
                _run_directions(page, cfg["nav_directions"])
            else:
                _run_directions(page, cfg["nav_directions"])
                elements = _extract_dom_elements(page)

            print(f"      Captured {len(elements)} deduplicated elements for {cfg['page_class']}.")
            results.append({
                "page_class": cfg["page_class"],
                "feature_file": cfg["feature_file"],
                "elements": elements
            })

        browser.close()
    return results

def _call_ollama(prompt: str) -> str:
    """Streams a single response from Ollama with high token limits."""
    stream = ollama.chat(
        model=MODEL_NAME,
        messages=[{"role": "user", "content": prompt}],
        stream=True,
        think=False,
        options={
            "temperature": 0.1,
            "num_ctx": 8192,
            "num_predict": 8192
        }
    )

    full_response = ""
    for chunk in stream:
        token = chunk["message"].get("content", "")
        print(token, end="", flush=True)
        full_response += token
    print("\n")

    blocks = re.findall(r"```(?:python)?\s*(.*?)```", full_response, re.DOTALL | re.IGNORECASE)
    return blocks[0].strip() if blocks else full_response.strip()

def generate_pom_and_bdd(elements: list[dict], page_class_name: str, feature_file_name: str) -> dict:
    """Generates POM class first, then uses it to generate matching BDD step definitions."""
    module_name = page_class_name.lower()

    print("\n--- Generating Page Object Model ---")
    pom_prompt = f"""
    You are an expert QA Automation Engineer. Create a Python Playwright Page Object Model class named `{page_class_name}` based strictly on the provided JSON list of interactive web elements.

    Rules:
    1. Import `Page` and `expect` from `playwright.sync_api`.
    2. For unique elements (`isRepeatingGroup` not present): define locators inside `__init__(self, page: Page)` using Playwright best practices (`get_by_test_id`, `get_by_role`, `get_by_label`, `get_by_placeholder`, or `locator`).
    3. For repeating element groups (`"isRepeatingGroup": true`): DO NOT hardcode individual locators in `__init__`. Instead, create a helper or action method that accepts a `runtime_value: str` parameter and formats the `parameterizedXpath`.
    4. Suffix static locator attributes (e.g., `_input`, `_btn`, `_link`, `_dropdown`) so they NEVER collide with method names.
    5. Output ONLY valid Python code inside a single ```python block.

    Interactive Elements JSON:
    {json.dumps(elements, indent=2)}
    """
    pom_code = _call_ollama(pom_prompt)

    print("\n--- Generating pytest-bdd Step Definitions ---")
    steps_prompt = f"""
    You are an expert QA Automation Engineer. Write `pytest-bdd` step definitions in Python that use the `{page_class_name}` class below.

    Rules:
    1. Import `scenarios, given, when, then, parsers` from `pytest_bdd`.
    2. Link to `scenarios('../features/{feature_file_name}')`.
    3. Assume a pytest fixture named `{module_name}` provides an initialized `{page_class_name}` instance.
    4. Write clean `@given`, `@when`, and `@then` steps calling only methods that exist in `{page_class_name}`.
    5. Output ONLY valid Python code inside a single ```python block.

    Page Object Model Code:
    ```python
    {pom_code}
    ```
    """
    steps_code = _call_ollama(steps_prompt)

    return {
        "pom_code": pom_code,
        "steps_code": steps_code
    }

def _resolve_root_specs(spec_arg: str | None) -> list[str]:
    """Finds spec files in the consuming repo's root directory (spec/*.md or page_spec.md)."""
    repo_root = os.getcwd()

    # 1. If user passed --spec explicitly, resolve it relative to their repo root
    if spec_arg:
        target = spec_arg if os.path.isabs(spec_arg) else os.path.join(repo_root, spec_arg)
        if not os.path.exists(target):
            raise FileNotFoundError(f"Spec file not found: {target}")
        return [target]

    # 2. Auto-discover all .md files inside <repo_root>/spec/
    spec_folder_files = sorted(glob.glob(os.path.join(repo_root, "spec", "*.md")))
    if spec_folder_files:
        return spec_folder_files

    # 3. Fallback to <repo_root>/page_spec.md
    root_spec = os.path.join(repo_root, "page_spec.md")
    if os.path.exists(root_spec):
        return [root_spec]

    raise FileNotFoundError(
        f"No spec files found in '{os.path.join(repo_root, 'spec')}' or '{root_spec}'. "
        "Run 'pom-gen --init' to create a starter spec in your repository."
    )

def _init_root_spec():
    """Creates <repo_root>/spec/page_spec.md in the consuming repository."""
    target_path = os.path.join(os.getcwd(), "spec", "page_spec.md")
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    if os.path.exists(target_path):
        print(f"'{target_path}' already exists. Skipping.")
        return

    with open(target_path, "w", encoding="utf-8") as f:
        f.write(DEFAULT_SPEC_TEMPLATE)
    print(f"Created '{target_path}'. Edit it and run 'pom-gen'.")

def main():
    parser = argparse.ArgumentParser(description="Generate Playwright POM & BDD files from root spec/*.md files.")
    parser.add_argument("--spec", default=None, help="Path to a specific Markdown spec file (default: all files in ./spec/*.md)")
    parser.add_argument("--out-dir", default=".", help="Target repository root directory (default: current directory)")
    parser.add_argument("--init", action="store_true", help="Create a starter spec/page_spec.md in the current repo root")
    args = parser.parse_args()

    if args.init:
        _init_root_spec()
        return

    spec_files = _resolve_root_specs(args.spec)
    out_root = os.path.abspath(args.out_dir)

    pages_dir = os.path.join(out_root, "pages")
    steps_dir = os.path.join(out_root, "steps")
    features_dir = os.path.join(out_root, "features")
    os.makedirs(pages_dir, exist_ok=True)
    os.makedirs(steps_dir, exist_ok=True)
    os.makedirs(features_dir, exist_ok=True)

    for spec_path in spec_files:
        print(f"\n=== Reading Spec: {spec_path} ===")
        spec = parse_spec_markdown(spec_path)

        print(f"1. Capturing {len(spec['pages'])} pages starting at {spec['base_url']}...")
        captured_pages = capture_multiple_pages(spec["base_url"], spec["pages"])

        print("\n2. Generating POM and BDD files for each captured page...")
        for item in captured_pages:
            page_class = item["page_class"]
            module_name = page_class.lower()

            generated = generate_pom_and_bdd(
                elements=item["elements"],
                page_class_name=page_class,
                feature_file_name=item["feature_file"]
            )

            pom_path = os.path.join(pages_dir, f"{module_name}.py")
            steps_path = os.path.join(steps_dir, f"test_{module_name}_steps.py")

            with open(pom_path, "w", encoding="utf-8") as f:
                f.write(generated["pom_code"])

            with open(steps_path, "w", encoding="utf-8") as f:
                f.write(generated["steps_code"])

            print(f"   Saved '{pom_path}' and '{steps_path}'.")

    print("\n3. All pages generated successfully!")

if __name__ == "__main__":
    main()