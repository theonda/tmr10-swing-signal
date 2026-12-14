"""DAILY WINNER SCANNER: intraday confirmation layer for TMR10 research.
Uses Yahoo Finance via yfinance (unofficial; quotes may be delayed or incomplete).
Never places orders and never labels a stock BUY without all hard gates.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
import yfinance as yf

JST = ZoneInfo("Asia/Tokyo")
UNIVERSE = {
    "8035.T": "東京エレクトロン",
    "6501.T": "日立製作所",
    "6098.T": "リクルートHD",
    "6758.T": "ソニーグループ",
    "1980.T": "ダイダン",
    "7936.T": "アシックス",
    "7011.T": "三菱重工業",
    "8766.T": "東京海上HD",
    "9433.T": "KDDI",
    "8012.T": "長瀬産業",
    "8591.T": "オリックス",
    "6504.T": "富士電機",
}

def _flat_download(ticker: str, period: str, interval: str) -> pd.DataFrame:
    frame = yf.download(
        ticker, period=period, interval=interval, auto_adjust=True,
        progress=False, threads=False, prepost=False,
    )
    if frame is None or frame.empty:
        raise ValueError("株価データなし")
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    required = ["Open", "High", "Low", "Close", "Volume"]
    frame = frame.loc[:, required].dropna().copy()
    return frame

def _jst_index(frame: pd.DataFrame) -> pd.DataFrame:
    idx = pd.DatetimeIndex(frame.index)
    if idx.tz is None:
        # Yahoo intraday timestamps normally carry an exchange timezone.
        idx = idx.tz_localize("Asia/Tokyo")
    else:
        idx = idx.tz_convert("Asia/Tokyo")
    frame.index = idx
    return frame

def _score_one(ticker: str, name: str, daily: pd.DataFrame,
               intraday: pd.DataFrame, tmr_score, sector_strong: bool,
               catalyst_confirmed: bool, now: datetime) -> dict:
    daily = daily.sort_index()
    if len(daily) < 55:
        raise ValueError("日足55本未満")
    last = daily.iloc[-1]
    prev = daily.iloc[-2]
    close = float(last["Close"])
    ma20 = float(daily["Close"].iloc[-21:-1].mean())
    ma50 = float(daily["Close"].iloc[-51:-1].mean())
    avg_vol20 = float(daily["Volume"].iloc[-21:-1].mean())
    prev_vol_ratio = float(prev["Volume"] / avg_vol20) if avg_vol20 else 0.0

    trend_points = 20 if close > ma20 > ma50 else (10 if close > ma20 else 0)
    volume_points = 10 if prev_vol_ratio >= 1.5 else (5 if prev_vol_ratio >= 1.0 else 0)
    catalyst_points = 10 if catalyst_confirmed else 0
    sector_points = 10 if sector_strong else 0
    tmr_points = 15 if tmr_score is not None and float(tmr_score) >= 80 else 0

    intraday = _jst_index(intraday).sort_index()
    today = now.date()
    session = intraday[(intraday.index.date == today) &
                       (intraday.index.time >= datetime.strptime("09:00", "%H:%M").time())]
    session = session[session.index <= pd.Timestamp(now)]
    if session.empty:
        raise ValueError("本日5分足がまだ取得できません")
    typical = (session["High"] + session["Low"] + session["Close"]) / 3
    total_volume = session["Volume"].clip(lower=0)
    cum_volume = float(total_volume.sum())
    vwap = float((typical * total_volume).sum() / cum_volume) if cum_volume > 0 else float("nan")
    last_price = float(session["Close"].iloc[-1])
    vwap_ok = pd.notna(vwap) and last_price > vwap
    vwap_points = 20 if vwap_ok else 0

    # Opening range is the first two completed 5-minute bars (09:00-09:10).
    opening = session.between_time("09:00", "09:09")
    opening_high = float(opening["High"].max()) if not opening.empty else float("nan")
    breakout_ok = (len(opening) >= 2 and pd.notna(opening_high)
                   and last_price > opening_high)
    breakout_points = 15 if breakout_ok else 0

    # Compare the current first-15-minute volume with the average first-15-minute
    # volume from the prior five sessions. If unavailable, score zero and disclose.
    volume_ratio_15m = None
    try:
        recent = _jst_index(_flat_download(ticker, "10d", "5m"))
        day_totals = []
        for day in sorted(set(recent.index.date)):
            if day >= today:
                continue
            bars = recent[(recent.index.date == day) &
                          (recent.index.time >= datetime.strptime("09:00", "%H:%M").time()) &
                          (recent.index.time < datetime.strptime("09:15", "%H:%M").time())]
            if len(bars) >= 2:
                day_totals.append(float(bars["Volume"].sum()))
        current_15 = session[session.index.time < datetime.strptime("09:15", "%H:%M").time()]
        if len(current_15) >= 2 and day_totals:
            baseline = sum(day_totals[-5:]) / len(day_totals[-5:])
            if baseline > 0:
                volume_ratio_15m = float(current_15["Volume"].sum() / baseline)
    except Exception:
        volume_ratio_15m = None
    relvol_points = 10 if volume_ratio_15m is not None and volume_ratio_15m >= 1.5 else (
        5 if volume_ratio_15m is not None and volume_ratio_15m >= 1.0 else 0
    )

    # Relative strength vs TOPIX over five completed sessions.
    rs_points = 0
    try:
        topix = _flat_download("1306.T", "1mo", "1d")
        if len(topix) >= 6 and len(daily) >= 6:
            stock_ret = float(close / daily["Close"].iloc[-6] - 1)
            topix_ret = float(topix["Close"].iloc[-1] / topix["Close"].iloc[-6] - 1)
            rs_points = 15 if stock_ret > topix_ret else 0
    except Exception:
        pass

    total = trend_points + volume_points + catalyst_points + sector_points + tmr_points + vwap_points + breakout_points + relvol_points + rs_points
    gates = {
        "TMR10>=80": tmr_score is not None and float(tmr_score) >= 80,
        "セクター強": bool(sector_strong),
        "VWAP上": bool(vwap_ok),
        "寄り付き高値突破": bool(breakout_ok),
        "初動出来高>=1.5倍": volume_ratio_15m is not None and volume_ratio_15m >= 1.5,
    }
    all_gates = all(gates.values())
    label = "買い候補" if total >= 80 and all_gates else (
        "上昇監視" if total >= 60 else "見送り"
    )
    return {
        "銘柄": name, "コード": ticker.replace(".T", ""),
        "合計点": total, "判定": label, "株価": round(last_price, 1),
        "VWAP": round(vwap, 1) if pd.notna(vwap) else None,
        "VWAP上": vwap_ok, "寄り付き高値突破": breakout_ok,
        "初動出来高倍率": round(volume_ratio_15m, 2) if volume_ratio_15m is not None else "データ不足",
        "前日出来高倍率": round(prev_vol_ratio, 2),
        "TMR10点": tmr_score if tmr_score is not None else "未入力",
        "セクター強": bool(sector_strong), "材料確認": bool(catalyst_confirmed),
        "根拠": " / ".join(k for k, v in gates.items() if v) or "必須条件未達",
    }

def render():
    st.subheader("DAILY WINNER SCANNER")
    st.caption("8:30は前日データによる暫定監視。9:15以降に5分足・VWAP・初動出来高で再判定。自動発注なし。")
    st.warning("株価はYahoo Financeの非公式データ経路です。寄り前の板・気配値は取得しません。遅延・欠損時は買い候補を出しません。")
    defaults = pd.DataFrame([
        {"銘柄": name, "コード": ticker.replace(".T", ""),
         "TMR10点": None, "セクター強": False, "材料確認": False}
        for ticker, name in UNIVERSE.items()
    ])
    st.write("TMR10点・セクター・材料は最新確認値を入力してください。未入力・未確認は通過扱いにしません。")
    edited = st.data_editor(
        defaults, hide_index=True, use_container_width=True, num_rows="fixed",
        column_config={
            "銘柄": st.column_config.TextColumn(disabled=True),
            "コード": st.column_config.TextColumn(disabled=True),
            "TMR10点": st.column_config.NumberColumn(min_value=0, max_value=100, step=1),
            "セクター強": st.column_config.CheckboxColumn(),
            "材料確認": st.column_config.CheckboxColumn(),
        },
        key="daily_winner_inputs",
    )
    c1, c2 = st.columns(2)
    c1.metric("更新時刻", datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"))
    now = datetime.now(JST)
    if now.time() < datetime.strptime("09:15", "%H:%M").time():
        st.info("9:15前です。寄り前の板情報は未取得のため、買い判定は行いません。")
    if st.button("上昇候補をスキャン", type="primary", key="daily_winner_scan"):
        if now.time() < datetime.strptime("09:15", "%H:%M").time():
            st.warning("9:15以降に再実行してください。")
            return
        rows, errors = [], []
        with st.spinner("日足・5分足・VWAP・TOPIX相対強度を確認中..."):
            for _, row in edited.iterrows():
                ticker = row["コード"] + ".T"
                try:
                    daily = _flat_download(ticker, "6mo", "1d")
                    intraday = _flat_download(ticker, "5d", "5m")
                    score = row["TMR10点"]
                    score = None if pd.isna(score) else float(score)
                    result = _score_one(
                        ticker, row["銘柄"], daily, intraday, score,
                        bool(row["セクター強"]), bool(row["材料確認"]), now,
                    )
                    rows.append(result)
                except Exception as exc:
                    errors.append(f"{row['銘柄']}: {exc}")
        if rows:
            out = pd.DataFrame(rows).sort_values(
                ["判定", "合計点"], ascending=[True, False]
            )
            st.session_state["daily_winner_results"] = out
            st.dataframe(out, hide_index=True, use_container_width=True)
            picks = out[out["判定"] == "買い候補"]
            st.success(f"買い候補：{len(picks)}銘柄")
            if picks.empty:
                st.info("必須条件をすべて満たす銘柄はありません。今日は見送りも正しい判断です。")
        if errors:
            st.warning("データ不足・判定除外：" + " / ".join(errors))
    elif "daily_winner_results" in st.session_state:
        st.dataframe(st.session_state["daily_winner_results"], hide_index=True, use_container_width=True)
    st.caption("買い候補には合計80点以上に加え、TMR10>=80・セクター強・VWAP上・寄り付き高値突破・初動出来高1.5倍以上を必須化。点数は確率ではなく条件充足度です。")
