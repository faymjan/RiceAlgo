"""Shared API error codes and exception type."""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    PARAM_INVALID = "PARAM_INVALID"
    IMAGE_DATA_INVALID = "IMAGE_DATA_INVALID"
    CROP_MASK_FAILED = "CROP_MASK_FAILED"
    CALCULATION_FAILED = "CALCULATION_FAILED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    NOT_FOUND = "NOT_FOUND"


class AppError(Exception):
    def __init__(self, code: ErrorCode, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = int(status_code)
