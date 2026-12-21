"""English presentation without changing business plans or signed capabilities.

The read parser is frozen for historical evaluations and may emit Chinese.
Known system messages have exact translations. Unrecognized Chinese model
feedback uses a status-specific English prompt, never a second model request.
Business names and user-entered text are expected to be English.
"""

import re

HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")

MESSAGES = {
    "自然语言模型尚未启用": "Natural-language model access is not enabled.",
    "自然语言模型尚未启用，请使用领用查询表单": "Natural-language model access is not enabled. Use the consumption query form.",
    "模型请求繁忙": "The model service is busy. Please try again later.",
    "模型请求繁忙，请稍后重试": "The model service is busy. Please try again later.",
    "模型网关暂不可用": "The model gateway is temporarily unavailable. Please try again later.",
    "模型网关暂不可用，请检查服务端配置或稍后重试": "The model gateway is temporarily unavailable. Check the server configuration or try again later.",
    "模型响应超时": "The model request timed out. Please try again later.",
    "模型响应超时，请稍后重试": "The model request timed out. Please try again later.",
    "无法连接模型网关": "Cannot connect to the model gateway.",
    "模型返回无效或未完整生成，请稍后重试；问题仍存在时请联系维护人员。": "The model returned an invalid or incomplete response. Please try again later or contact the maintainer.",
    "暂不支持含“或／或者／OR”的条件，请分别查询或改为同时满足的条件。": "OR conditions are not supported. Submit separate queries or require all conditions to match.",
    "仓库名称对应多个仓库，请选择具体仓库后重新提交。": "Multiple warehouses have this name. Select a specific warehouse and submit again.",
    "问题中的仓库与所选仓库不同，请统一仓库后重新提交。": "The warehouse in your question differs from your selection. Use the same warehouse and submit again.",
    "请指定要查询的仓库；选择仓库后可直接重新提交原问题。": "Select the warehouse to query, then submit your question again.",
    "请明确有效的时间范围：带时区的起止时间或 1–365 天；结束时间不能在未来，不能同时使用两种时间条件。": "Specify either a start and end time with time zones or a period of 1–365 days. The end cannot be in the future. Do not combine both period formats.",
    "已按确认的条件查询领用出库毛量和当前库存。": "Gross consumption issues and current stock were queried using the validated conditions.",
    "预览凭证无效或已被修改，请重新预览。": "The preview token is invalid or has been modified. Create a new preview.",
    "选择商品前请先明确仓库。": "Select a warehouse before selecting a product.",
    "不支持或条件、批量或多目标领用，请拆成单商品操作。": "OR conditions, batch issues and multiple targets are not supported. Submit one product at a time.",
    "仓库重名，请选择具体仓库后重新预览。": "Multiple warehouses have this name. Select a specific warehouse and preview again.",
    "所选仓库与问题中的仓库不同，请统一后重新预览。": "The selected warehouse differs from the one in your request. Use the same warehouse and preview again.",
    "请指定领用出库的仓库。": "Select the warehouse for this stock issue.",
    "所选商品与问题中的商品不同，请统一名称或SKU。": "The selected product differs from the one in your request. Use the same product name or SKU.",
    "请明确该仓库内的唯一商品SKU或选择具体商品。": "Specify a unique product SKU in this warehouse or select a specific product.",
    "当前库存不足，不能生成此领用预览。": "Insufficient stock. A preview cannot be created for this quantity.",
    "尚未出库；请核对仓库、商品和数量，确认后才会扣减。": "Stock has not been deducted. Check the warehouse, product and quantity; stock is deducted only after confirmation.",
    "该请求标识已有不同操作，请联系维护人员。": "This request ID belongs to a different operation. Contact the maintainer.",
    "预览已过期，请重新预览并确认。": "The preview has expired. Create and confirm a new preview.",
    "商品已停用或不存在，请重新预览。": "The product is inactive or no longer exists. Create a new preview.",
    "当前库存不足，本次未扣减。": "Insufficient stock. No stock was deducted.",
    "库存或商品信息已变化，请重新预览后确认。": "Stock or product details have changed. Create and review a new preview before confirming.",
}


def english_message(value):
    """Localize a system error; do not echo unknown Chinese service text."""
    text = str(value or "")
    return MESSAGES.get(
        text,
        "Unable to complete this request. Please review your input and try again."
        if HAN.search(text)
        else text,
    )


def english_feedback(value, status, operation="query"):
    text = str(value or "")
    if text in MESSAGES or not HAN.search(text):
        return english_message(text)
    if status == "clarification_required":
        fields = []
        for hints, label in [
            (("仓库",), "warehouse"),
            (("商品", "SKU", "sku"), "product name or SKU"),
            (("数量", "多少", "几件", "几个"), "quantity"),
            (("单位",), "native inventory unit (items, pieces or units)"),
            (("时间", "日期", "天数", "几天"), "time period"),
        ]:
            if any(hint in text for hint in hints):
                fields.append(label)
        if fields:
            return (
                "Please clarify the "
                + ", ".join(fields)
                + " and submit the complete request again."
            )
        if operation == "outbound":
            return "Please specify one warehouse, one product and a positive whole-number quantity in native inventory units, then preview again."
        return "Please clarify the warehouse, time period and query conditions, then submit again."
    if status == "unsupported":
        if operation == "outbound":
            return "This request is not supported. Only an immediate consumption issue for one product in one warehouse can be previewed."
        return "This request is not supported. Use a consumption and current-stock query for one warehouse."
    if status == "denied":
        return "Access denied. You do not have permission for this warehouse or operation."
    return "Please review the request and submit again."


def english_reason(value):
    text = str(value or "")
    if text == "自然语言领用出库":
        return "Natural-language consumption issue"
    # A model can translate an English purpose into Chinese. Keep that output
    # out of the page without modifying the signed preview or stored history.
    if HAN.search(text):
        return "Purpose recorded with this stock movement."
    return text


def english_detail(detail):
    if isinstance(detail, str):
        return english_message(detail)
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return {**detail, "message": english_message(detail["message"])}
    return detail
