import asyncio
import time
from datetime import datetime
from typing import List

from gsuid_core.aps import scheduler
from gsuid_core.logger import logger
from gsuid_core.models import Event

from ..utils.api.model import AccountBaseInfo, DailyData
from ..utils.database.models import WavesStaminaRecord
from ..utils.mail_logger import get_mail_logger
from ..utils.status_store import record_fail, record_success
from ..utils.database.waves_user_activity import WavesUserActivity
from ..roverreminder_config.roverreminder_config import RoverReminderConfig
from . import process_uid

mail_logger = get_mail_logger()
_task_lock = asyncio.Lock()

TOWER_NOTIFY_SECONDS = 2 * 86400


def _collect_items(daily_info: DailyData, account_info: AccountBaseInfo, now: datetime) -> List[str]:
    items = []
    now_ts = int(now.timestamp())

    live = daily_info.livenessData
    if live.total and live.cur < live.total:
        items.append(f"活跃度未满：{live.cur}/{live.total}")

    if now.weekday() == 6 and account_info.weeklyInstCountLimit:
        boss_left = account_info.weeklyInstCountLimit - (account_info.weeklyInstCount or 0)
        if boss_left > 0:
            items.append(f"周本剩余 {boss_left} 次")

    for name, data in (("逆境深塔", daily_info.towerData), ("冥歌海墟", daily_info.slashTowerData)):
        if not data or data.cur != 0:
            continue
        remain = data.refreshTimeStamp - now_ts
        if 0 < remain <= TOWER_NOTIFY_SECONDS:
            items.append(f"{name}未挑战，{remain // 3600} 小时后重置")

    return items


async def _handle_task_record(record: WavesStaminaRecord, now: datetime) -> None:
    if not record.uid or record.stamina_push_switch != "on" or not record.user_email:
        return
    if record.email_fail_count is not None and record.email_fail_count >= 5:
        logger.debug(f"[体力推送·任务提醒] 跳过 uid={record.uid}：连续失败次数过多 ({record.email_fail_count})")
        return

    active_days = RoverReminderConfig.get_config("ActiveUserDays").data
    if active_days and active_days > 0:
        is_active = await WavesUserActivity.is_user_active(
            record.user_id,
            record.bot_id,
            record.bot_self_id or "",
            active_days,
        )
        if not is_active:
            logger.debug(f"[体力推送·任务提醒] 跳过 uid={record.uid}：不活跃")
            return

    ev = Event(
        user_id=record.user_id,
        bot_id=record.bot_id,
        bot_self_id=record.bot_self_id or "",
    )
    data = await process_uid(record.uid, ev)
    if not data:
        logger.debug(f"[体力推送·任务提醒] uid={record.uid} API查询失败或CK失效，未发送邮件")
        return

    daily_info = data["daily_info"]
    account_info = data["account_info"]
    items = _collect_items(daily_info, account_info, now)
    if not items:
        logger.debug(f"[体力推送·任务提醒] uid={record.uid} 无未完成项")
        return

    try:
        from ..mail.send import send_task_email
    except Exception as e:
        logger.warning(f"[体力推送·任务提醒] 邮件发送模块未就绪: {e}")
        return

    ok = False
    msg = ""
    try:
        ok, msg = await send_task_email(
            record.user_email,
            record.uid,
            items,
            now.strftime("%Y-%m-%d %H:%M:%S"),
            daily_info,
            account_info,
            record.user_id,
            record.bot_id,
            record.bot_self_id or "",
        )
    except Exception as e:
        msg = str(e)
        logger.debug(f"[体力推送·任务提醒] 邮件发送异常 uid={record.uid} reason={msg}")

    try:
        await WavesStaminaRecord.update_email_status(
            user_id=record.user_id,
            bot_id=record.bot_id,
            bot_self_id=record.bot_self_id or "",
            uid=record.uid,
            email_last_try_time=int(time.time()),
            email_send_success=ok,
            email_fail_count=0 if ok else (record.email_fail_count or 0) + 1,
        )
    except Exception:
        logger.exception("[体力推送·任务提醒] 更新邮件状态失败")

    items_text = "；".join(items)
    if ok:
        record_success()
        mail_logger.info(
            f"任务提醒发送成功 uid={record.uid} user_id={record.user_id} email={record.user_email} items={items_text}"
        )
    else:
        record_fail()
        mail_logger.warning(
            f"任务提醒发送失败 uid={record.uid} user_id={record.user_id} email={record.user_email} items={items_text} reason={msg}"
        )


@scheduler.scheduled_job("cron", minute=0, id="roverreminder_task_check")
async def roverreminder_task_check():
    if not RoverReminderConfig.get_config("EnableTaskPush").data:
        return
    now = datetime.now()
    if now.hour != RoverReminderConfig.get_config("TaskPushHour").data:
        return
    if _task_lock.locked():
        logger.debug("[体力推送·任务提醒] 定时检查跳过：已有任务运行中")
        return

    async with _task_lock:
        try:
            records = await WavesStaminaRecord.get_all_records()
        except Exception:
            logger.exception("[体力推送·任务提醒] 查询体力记录失败")
            return

        logger.info(f"[体力推送·任务提醒] 开始检查，记录数={len(records)}")
        for record in records:
            try:
                await _handle_task_record(record, now)
            except Exception:
                logger.exception(f"[体力推送·任务提醒] 处理记录失败 uid={record.uid}")
