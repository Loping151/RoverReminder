from typing import ClassVar

from core_kuro.api import KuroApi, KuroApiResp
from .model import DailyData, AccountBaseInfo


class ReminderResp(KuroApiResp):
    notify_master: ClassVar[bool] = False


class ReminderApi(KuroApi):
    resp_model = ReminderResp


waves_api = ReminderApi()

__all__ = ["waves_api", "KuroApiResp", "DailyData", "AccountBaseInfo"]
