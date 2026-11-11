"""无需初始化模型即可清除会话的原生图及子图 checkpoint。"""

from contextlib import closing
from pathlib import Path
import sqlite3

from engine_agent.core.identifiers import validate_session_id


def delete_native_thread(checkpoint_path: Path, session_id: str) -> None:
    """只打开已有数据库；按 thread 删除所有 namespace，允许重复清理。"""
    safe_session = validate_session_id(session_id)
    path = Path(checkpoint_path)
    if not path.exists():
        return

    from langgraph.checkpoint.sqlite import SqliteSaver

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as connection:
        SqliteSaver(connection).delete_thread(safe_session)
