"""计量中心多实验室量具比对应用。

模块划分:
  db.py      SQLite 连接与建表
  stats.py   线性换算与平方和分解(实验室内波动 / 实验室间偏移)
  samples.py 确定性样例数据
  routes.py  HTTP 路由
"""
import os

from .db import init_db
from .routes import bp


def create_app(db_path: str | None = None):
    from flask import Flask

    app = Flask(__name__)
    app.config["DB_PATH"] = db_path or os.environ.get(
        "METRO_DB_PATH", os.path.join(os.getcwd(), "metrology.db")
    )
    app.register_blueprint(bp)

    @app.teardown_appcontext
    def _close_db(exc):  # pragma: no cover - 框架钩子
        from .db import close_db

        close_db(exc)

    with app.app_context():
        init_db()
    return app
