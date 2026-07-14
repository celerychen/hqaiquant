from typing import List

class DownloadBase:
    def login(self):
        pass

    def logout(self):
        pass

    def download_k_data(self, code, start_date, end_date, adjust, freq):
        raise NotImplementedError

    def get_all_stocks(self) -> List[str]:
        raise NotImplementedError

    def get_stock_name(self, code: str) -> str:
        raise NotImplementedError

    def get_last_trade_day(self) -> str:
        raise NotImplementedError