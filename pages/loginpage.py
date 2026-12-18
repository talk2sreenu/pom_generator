from playwright.sync_api import Page, expect


class LoginPage:
    def __init__(self, page: Page):
        self._input_username = page.get_by_test_id("username")
        self._input_password = page.get_by_test_id("password")
        self._btn_login = page.get_by_test_id("login-button")

    def login(self, username: str, password: str) -> None:
        """Performs the login action with provided credentials."""
        self._input_username.fill(username)
        self._input_password.fill(password)
        self._btn_login.click()
        
        # Optional: Add assertions here if needed based on expected behavior
        # expect(...).to_be_visible(...)