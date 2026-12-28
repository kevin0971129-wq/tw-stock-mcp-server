"""錯誤類別。所有「抓不到資料」都用例外表達，絕不回傳假資料或空陣列假裝成功。"""

from __future__ import annotations


class DataSourceError(Exception):
    """資料來源出錯（HTTP 錯誤、逾時、格式不符…）。訊息是給人看的中文。"""

    def __init__(self, message: str, *, source: str | None = None, url: str | None = None, status: int | None = None):
        super().__init__(message)
        self.message = message
        self.source = source
        self.url = url
        self.status = status

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class NoDataError(DataSourceError):
    """來源有正常回應，但明確表示「沒有資料」（例如假日、代號不存在、當月尚未公布）。"""


class FieldMappingError(DataSourceError):
    """回應格式跟 mappings.py 的欄位對應不符。訊息會列出實際收到的欄位，方便修改。"""
