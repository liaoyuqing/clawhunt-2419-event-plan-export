"""python -m event_plan_export 启动开发服务器。"""
from __future__ import annotations

import uvicorn


def main() -> None:
    uvicorn.run("event_plan_export.main:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
