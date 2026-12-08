"""Column names used by the feedback workflow."""
import os

COMPANY_TITLE = "企业名称"
CREATOR_TITLE = "创建人"
DEFAULT_STATUS_TEXT = "未处理"
DESCRIPTION_TITLE = "背景/应用场景/痛点/需求描述"
FEEDBACK_DATE_TITLE = "反馈日期"
PRIORITY_TITLE = "程度/优先级"
STATUS_TITLE = "状态"
TOPIC_TITLE = "主题"

B_TO_A_SYNC_TITLES = {
    STATUS_TITLE,
    "回复截图",
    os.environ.get("WECOM_SHEET_REPLY_COLUMN") or "处理回复",
    os.environ.get("WECOM_SHEET_TRACKER_COLUMN") or "工单链接",
}
