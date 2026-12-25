"""采集适配器子包：统一 SourceAdapter 接口，支持单源隔离与按需插拔。"""

from .base import RunContext, SourceAdapter

__all__ = ["RunContext", "SourceAdapter"]
