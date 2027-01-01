"""功能模块基类"""
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional


class BaseClientModule(ABC):
    """客户端功能模块基类"""

    module_name: str = ""

    @abstractmethod
    def handle_command(self, action: str, data: dict) -> dict:
        """处理来自服务器的命令"""
        pass

    @abstractmethod
    def handle_sync(self, action: str, data: dict) -> dict:
        """处理配置同步"""
        pass

    @abstractmethod
    def get_status(self) -> dict:
        """获取当前状态"""
        pass

    @abstractmethod
    def get_config(self) -> dict:
        """获取当前配置"""
        pass
