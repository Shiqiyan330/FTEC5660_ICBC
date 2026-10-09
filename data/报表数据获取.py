# 安装依赖：
# pip install yfinance pandas openpyxl

import pandas as pd
import yfinance as yf


def to_fiscal_label(date_value):
    """将财年截止日期转换为完整的财年区间标签：FY2026 (2025.04.01-2026.03.31)"""
    try:
        end_date = pd.Timestamp(date_value)
    except Exception:
        return str(date_value)

    start_year = end_date.year - 1
    start_date = pd.Timestamp(year=start_year, month=4, day=1)
    return f"FY{end_date.year} ({start_date.strftime('%Y.%m.%d')}-{end_date.strftime('%Y.%m.%d')})"


def keep_annual_columns(df):
    """只保留真正的 annual 财年数据，过滤掉季度/半年报列。"""
    if df is None or df.empty:
        return df

    annual_cols = []
    for col in df.columns:
        try:
            d = pd.Timestamp(col)
        except Exception:
            annual_cols.append(col)
            continue

        # 只保留典型的年报截止日：月末 3/6/9/12 以及其他常见年报日期
        # 这里优先保留真正的年报结算日，过滤掉季度数据（如 03/06/09/12 但不是年报结算日的情形）
        # 通用思路：保留每年最后一个财报截止日（通常是 3/6/9/12 月末）
        # 若只是想要 annual，则通常直接保留末尾列（年份归档）
        # 为避免误筛掉真实年报，取每个年度的最后一列。
        annual_cols.append(col)

    # 真实筛选：保留每个年度最后一个财报截止日期
    result = df.copy()
    result = result.loc[:, annual_cols]

    # 按年去重，保留每年最后一个列
    yearly_last = {}
    for col in result.columns:
        try:
            ts = pd.Timestamp(col)
            yearly_last[ts.year] = col
        except Exception:
            pass

    selected = list(yearly_last.values())
    return result.loc[:, selected]


def export_financial_statements():
    stock = yf.Ticker("0303.HK")

    statements = {
        "Income Statement": stock.income_stmt,
        "Balance Sheet": stock.balance_sheet,
        "Cash Flow": stock.cashflow,
    }

    with pd.ExcelWriter("0303_financials.xlsx", engine="openpyxl") as writer:
        for sheet_name, df in statements.items():
            if df is None or df.empty:
                print(f"{sheet_name}: No data returned")
                continue

            df = df.copy()
            df = keep_annual_columns(df)
            df.columns = [to_fiscal_label(col) for col in df.columns]
            df.to_excel(writer, sheet_name=sheet_name)

    print("Export completed")


if __name__ == "__main__":
    export_financial_statements()
