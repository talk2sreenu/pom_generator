from playwright.sync_api import Page, expect

class InventoryPage:
    def __init__(self, page: Page):
        self._input_username = page.get_by_test_id("username")
        self._input_password = page.get_by_test_id("password")
        self._btn_login = page.get_by_test_id("login-button")

    def login(self, username: str, password: str) -> None:
        self._input_username.fill(username)
        self._input_password.fill(password)
        self._btn_login.click()