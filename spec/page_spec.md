# Portal Generation Spec

## Base Configuration
- **Base URL:** https://www.saucedemo.com

## Page: LoginPage
- **Feature File:** login.feature
- **Capture Before Navigation:** true

### Navigation Directions
1. fill:Username:standard_user
2. fill:Password:secret_sauce
3. click:Login

## Page: InventoryPage
- **Feature File:** inventory.feature
- **Capture Before Navigation:** true

### Navigation Directions
<!-- Leave empty if you only want to capture this page after arriving from LoginPage -->