#!/usr/bin/env python3
"""
Logger Utility
==============
Standardized logging setup with file and console handlers.
"""

import os
import logging
from datetime import datetime


def setup_logger(name: str, level: str = "INFO", log_dir: str = "logs") -> logging.Logger:
    """Configure a logger with console and file handlers."""

    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "%(asctime)s | %(name)-20s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    logger.addHandler(console)

    # File handler
    os.makedirs(log_dir, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    file_path = os.path.join(log_dir, f"{name}_{today}.log")
    file_handler = logging.FileHandler(file_path)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger

