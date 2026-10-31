"""ASGI 入口：只在这里实例化应用，导入 factory 本身没有副作用。"""

from app.factory import create_app

app = create_app()
