"""Generate the synthetic financial workbook with UTF-8 source labels."""

from pathlib import Path

import pandas as pd


def main():
    output = Path(__file__).resolve().parents[1] / "data/demo/financials.xlsx"
    frame = pd.DataFrame(
        {
            "指标": ["流动资产", "流动负债"],
            "数值": [65000000, 18000000],
            "单位": ["HKD", "HKD"],
            "期间": [2025, 2025],
        }
    )
    frame.to_excel(output, sheet_name="财务指标", index=False)
    restored = pd.read_excel(output)
    assert list(restored.columns) == list(frame.columns)
    assert restored["数值"].tolist() == [65000000, 18000000]


if __name__ == "__main__":
    main()
