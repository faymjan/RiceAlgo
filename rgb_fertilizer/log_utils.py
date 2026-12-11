# log_utils.py
import logging
import os
from pathlib import Path
from datetime import datetime


def setup_logger(output_dir=None, level=logging.INFO):
    """
    配置日志系统，支持输出到控制台和文件
    :param output_dir: 如果提供，则同时写入 analysis.log 到该目录
    :param level: 日志级别（DEBUG/INFO/WARNING/ERROR）
    """
    # 创建 logger
    logger = logging.getLogger("nyygfx")
    logger.setLevel(level)

    # 创建 formatter
    formatter = logging.Formatter(
        '[%(asctime)s] %(levelname)s: %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # 控制台 handler（避免重复）
    has_console = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in logger.handlers
    )
    if not has_console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    # 文件 handler（如果提供了 output_dir）
    if output_dir:
        log_path = os.path.abspath(os.path.join(output_dir, "analysis.log"))
        has_file = any(
            isinstance(h, logging.FileHandler)
            and os.path.abspath(getattr(h, "baseFilename", "")) == log_path
            for h in logger.handlers
        )
        if not has_file:
            file_handler = logging.FileHandler(log_path, encoding='utf-8')
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

    return logger


def close_output_file_handlers(output_dir: str, *, logger_name: str = "nyygfx") -> int:
    """Close task-scoped file logs before Windows renames their parent directory.

    ``logging.FileHandler`` keeps ``analysis.log`` open for the process lifetime
    unless it is detached.  Windows then legitimately rejects a rename of the
    result directory.  Only handlers rooted under this completed task directory
    are removed; the shared console logger and other task logs stay intact.
    """

    root = Path(output_dir).expanduser().resolve()
    logger = logging.getLogger(logger_name)
    closed = 0
    for handler in list(logger.handlers):
        if not isinstance(handler, logging.FileHandler):
            continue
        try:
            filename = Path(handler.baseFilename).expanduser().resolve()
            filename.relative_to(root)
        except (OSError, ValueError):
            continue
        logger.removeHandler(handler)
        handler.close()
        closed += 1
    return closed
