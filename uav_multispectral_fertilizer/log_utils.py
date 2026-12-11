# log_utils.py
import logging
import os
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

    # 控制台 handler
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers):
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    # 文件 handler（如果提供了 output_dir）
    if output_dir:
        log_path = os.path.abspath(os.path.join(output_dir, "analysis.log"))
        exists = any(
            isinstance(h, logging.FileHandler)
            and os.path.abspath(getattr(h, "baseFilename", "")) == log_path
            for h in logger.handlers
        )
        if not exists:
            file_handler = logging.FileHandler(log_path, encoding='utf-8')
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

    return logger