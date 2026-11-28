"""Separate archive of independently located primary sources; no paid calls."""
from . import fetch_pilot_sources as archive

archive.OUTPUT = archive.ROOT / "evidence/real-pilot-20261011/public-sources-supplement"
archive.SOURCES = [
    ("szse-rules-2023-formal-notice", "https://www.szse.cn/lawrules/rule/repeal/rules/t20230217_598773.html", "html", "正式2023修订通知；与错误征求稿分开保存"),
    ("szse-rules-2023-formal", "https://docs.static.szse.cn/www/lawrules/rule/repeal/rules/W020230217564423808793.pdf", "pdf", "正式2023修订版；历史适用还需生效通知及专项变更"),
    ("szse-rules-2023-effective", "https://www.szse.cn/www/investor/index/update/t20230510_600325.html", "html", "官方生效说明；不据网页读取时间填历史known_at"),
    ("szse-rules-2026-replacement", "https://www.szse.cn/lawrules/rule/trade/t20260424_620190.html", "html", "事后废止关系核对；新规不倒用于2025"),
    ("csi300-methodology", "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000300_Index_Methodology_cn.pdf", "pdf", "价格指数与全收益指数口径；不证明逐日历史版本"),
    ("pingan-annual-2024", "https://static.cninfo.com.cn/finalpage/2025-03-15/1222806505.PDF", "pdf", "2024股份变动的事后完整性核对，不倒填历史公开时间"),
    ("pingan-annual-2025", "https://static.cninfo.com.cn/finalpage/2026-03-21/1225022887.PDF", "pdf", "2025已实施权益与发行送转覆盖的事后核对；2026提出的预案不得入2025账"),
    ("sse-calendar-2024", "https://www.sse.com.cn/disclosure/announcement/general/c/c_20231226_5733939.shtml", "html", "指数预热期涉及的沪市2024官方休市安排"),
    ("stamp-tax-law-2021", "https://shanghai.chinatax.gov.cn/zcfw/zcfgk/yhs/202106/t458595.html", "html", "正式印花税法第三条、税率表和施行日期；结合2023减半公告"),
    ("sse-transfer-fee-current", "https://one.sse.com.cn/onething/gptz/", "html", "当前官方投资者费用说明；不能单独证明2024至2025有效版本"),
]

if __name__ == "__main__":
    archive.main()
