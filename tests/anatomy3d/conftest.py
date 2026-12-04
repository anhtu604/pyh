def pytest_configure(config):
    config.addinivalue_line("markers", "slow: requires Blender and renders anatomy frames")
