import streamlit as st
import pandas as pd
import psycopg2
import requests
import io
import json
from datetime import date, timedelta
from pathlib import Path

st.set_page_config(page_title="ME Validation", page_icon="📊", layout="wide")

# ── Password gate ─────────────────────────────────────────────────────────────
APP_PASSWORD = st.secrets["APP_PASSWORD"]

if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.title("📊 Accounting Month-End Validation")
    pw = st.text_input("Enter password to continue", type="password")
    if st.button("Login", use_container_width=True):
        if pw == APP_PASSWORD:
            st.session_state.authenticated = True
            st.rerun()
        else:
            st.error("Incorrect password.")
    st.stop()

# ── Credentials from Streamlit Secrets ──────────────────────────────────────
TABLEAU_SERVER  = st.secrets["TABLEAU_SERVER"]
TABLEAU_SITE    = st.secrets["TABLEAU_SITE"]
TABLEAU_TOKEN_NAME   = st.secrets["TABLEAU_TOKEN_NAME"]
TABLEAU_TOKEN_SECRET = st.secrets["TABLEAU_TOKEN_SECRET"]

REDSHIFT_HOST = st.secrets.get("REDSHIFT_HOST", "edwreplica.ci0plcdfijlw.us-west-2.redshift.amazonaws.com")
REDSHIFT_USER = st.secrets["REDSHIFT_USER"]
REDSHIFT_PASS = st.secrets["REDSHIFT_PASSWORD"]

# ── Month-end date ────────────────────────────────────────────────────────────
today = date.today()
MONTH_END_DATE = date(today.year, today.month, 1) - timedelta(days=1)

# ── Tableau view paths ────────────────────────────────────────────────────────
VIEW_PATHS = [
    "Accounting-DailyPositionsReportingPCL/Validation",
    "Accounting-DailyPositionsReportingPCL-PreviousMonthEnd/Validation_1",
    "Accounting-DailyPositionsReportingPL/Validation",
    "Accounting-DailyPositionsReportingPL-PreviousMonthEnd/Validation",
    "Accounting-PCLPositionsReplineReport/Validation",
    "Accounting-PCLPositionsReplineReport-PreviousMonthEnd/Validation",
    "Accounting-PLPositionsReplineReport/Validation",
    "Accounting-PLPositionsReplineReport-PreviousMonthEnd/Validation",
    "AutoDailyPositionsReporting/Validation",
    "AutoDailyPositionsReporting-PreviousMonthEnd/Validation",
    "AutoPositionsReplineReport/Validation",
    "AutoPositionsReplineReport-PreviousMonthEnd/Validation",
    "BNPLDailyPositionsReporting-CurrentMonthEnd/Validation",
    "BNPLDailyPositionsReporting-PreviousMonthEnd/Validation",
    "BNPLPositionsReplineReport-CurrentMonthEnd/Validation",
    "BNPLPositionsReplineReport-PreviousMonthEnd/Validation",
    "HIDailyPositionsReporting/Validation",
    "HIDailyPositionsReporting-PreviousMonthEnd/Validation",
    "HIPositionsReplineReport/Validation",
    "HIPositionsReplineReport-PreviousMonthEnd/Validation",
    "AutoConsolidated/Validation",
    "HIConsolidated/Validation",
    "PCLConsolidated/Validation",
    "PLConsolidated/Validation",
    "RealizedIRRbyVintage/Validation",
]

# ── SQL ───────────────────────────────────────────────────────────────────────
PBAL_SQL = """
select case when processing_date::date = date_trunc('month', getdate())-1 THEN 'PCL - Current Month End'
WHEN processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1 THEN 'PCL - Previous Month End' END AS title,sum(principal_balance) from core.loan_position_snapshot_subline
where (processing_date::date = date_trunc('month', getdate())-1 OR processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1) group by 1
UNION ALL
select case when processing_date::date = date_trunc('month', getdate())-1 THEN 'PL - Current Month End'
WHEN processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1 THEN 'PL - Previous Month End' END AS title, sum(principal_balance) from core.loan_position_snapshot
where (processing_date::date = date_trunc('month', getdate())-1 OR processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1) AND lir_issuance_bank != 'UPGRADE_INDIRECT_AUTO' group by 1
UNION ALL
select case when processing_date::date = date_trunc('month', getdate())-1 THEN 'Auto - Current Month End'
WHEN processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1 THEN 'Auto - Previous Month End' END AS title,sum(principal_balance) from core.loan_position_snapshot
where (processing_date::date = date_trunc('month', getdate())-1 OR processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1) and lir_issuance_bank = 'UPGRADE_INDIRECT_AUTO' group by 1
UNION ALL
select case when current_process_date::date = date_trunc('month', getdate())-1 THEN 'HI - Current Month End'
WHEN current_process_date::date = date_trunc('month', date_add('month',-1,getdate()))-1 THEN 'HI - Previous Month End' END AS title,sum(principal_balance) from core.loan_position_snapshot_subline_hicl
where (current_process_date::date = date_trunc('month', getdate())-1 OR current_process_date::date = date_trunc('month', date_add('month',-1,getdate()))-1) group by 1
UNION ALL
select case when processing_date::date = date_trunc('month', getdate())-1 THEN 'BNPL - Current Month End'
WHEN processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1 THEN 'BNPL - Previous Month End' END AS title,sum(principal_balance) from core.loan_position_snapshot_bnpl
where (processing_date::date = date_trunc('month', getdate())-1 OR processing_date::date = date_trunc('month', date_add('month',-1,getdate()))-1) group by 1
UNION ALL
(with cte as(
select distinct ir.loan_id, lps.investor_id, lps.investor_name, ia.name, ia.id, ir.investment_account_id,
ir.period_yearmonth, ir.period_start_date, ir.period_end_date, ir.principal_balance_month_end,
case when ia.product_sub_type = 'INDIRECT_AUTO' THEN 'INDIRECT_AUTO'
when lps.auto_secured_type='AUTO_REFINANCE' then 'AUTO_REFI'
else 'PERSONAL_LOAN' end as "PRODUCT_TYPE",
ir.interest_paid + ir.interest_adjusted - ir.total_fees - ir.gross_chargeoffs + ir.recoveries - ir.accrued_interest_purchased as Net_income,
lps.origination_date, TO_CHAR(DATE_TRUNC('quarter', lps.origination_date), 'YYYY "Q"Q') as quarter_year,
TO_DATE(ir.period_yearmonth, 'YYYYMM') AS yearmonth, lps.processing_date,
Lag(Net_income, 1) OVER (partition by ir.loan_id order by yearmonth DESC) as lag_net_income,
Net_income + lag_net_income second_month_net
from dw_investor.investor_returns ir inner join core.loan_position_snapshot lps on ir.loan_id = lps.loan_id
left join invmgt.investment_account ia on ir.investment_account_id = ia.id
where lps.processing_date in (select max(processing_date) from core.loan_position_snapshot)
and lps.processing_date < DATEADD(HOUR, 7, lps.processing_date))
select 'Realized IRR' as title, sum(principal_balance_month_end) as principal_balance_month_end
from cte where period_yearmonth in (select max(period_yearmonth) from cte) group by 1)
"""

ANOMALY_SQL = """
WITH daily_balances AS (
    SELECT 'PCL' AS product_type, processing_date::date AS processing_date, SUM(principal_balance) AS balance
    FROM core.loan_position_snapshot_subline GROUP BY 1, 2
    UNION ALL
    SELECT 'PL', processing_date::date, SUM(principal_balance)
    FROM core.loan_position_snapshot WHERE lir_issuance_bank != 'UPGRADE_INDIRECT_AUTO' GROUP BY 1, 2
    UNION ALL
    SELECT 'Auto', processing_date::date, SUM(principal_balance)
    FROM core.loan_position_snapshot WHERE lir_issuance_bank = 'UPGRADE_INDIRECT_AUTO' GROUP BY 1, 2
    UNION ALL
    SELECT 'HI', current_process_date::date, SUM(principal_balance)
    FROM core.loan_position_snapshot_subline_hicl GROUP BY 1, 2
    UNION ALL
    SELECT 'BNPL', processing_date::date, SUM(principal_balance)
    FROM core.loan_position_snapshot_bnpl GROUP BY 1, 2
),
with_lags AS (
    SELECT product_type, processing_date, balance,
           LAG(balance, 1) OVER (PARTITION BY product_type ORDER BY processing_date) AS balance_prior_day
    FROM daily_balances
),
with_changes AS (
    SELECT product_type, processing_date, balance, balance_prior_day,
           CASE WHEN balance_prior_day IS NOT NULL AND balance_prior_day != 0
               THEN (balance - balance_prior_day) / balance_prior_day::FLOAT END AS dod_pct_change
    FROM with_lags
),
window_stats AS (
    SELECT product_type, AVG(dod_pct_change) AS dod_rolling_mean,
           STDDEV(dod_pct_change) AS dod_rolling_stddev
    FROM with_changes WHERE processing_date >= CURRENT_DATE - 61 GROUP BY product_type
)
SELECT d.product_type, d.processing_date, d.balance, d.balance_prior_day, d.dod_pct_change,
    s.dod_rolling_mean, s.dod_rolling_stddev,
    s.dod_rolling_mean + (2 * s.dod_rolling_stddev) AS dod_upper_bound,
    s.dod_rolling_mean - (2 * s.dod_rolling_stddev) AS dod_lower_bound,
    CASE WHEN d.dod_pct_change > s.dod_rolling_mean + (2 * s.dod_rolling_stddev)
              OR d.dod_pct_change < s.dod_rolling_mean - (2 * s.dod_rolling_stddev)
         THEN 1 ELSE 0 END AS dod_alert
FROM with_changes d JOIN window_stats s ON d.product_type = s.product_type
ORDER BY d.product_type, d.processing_date
"""


# ── Helpers ───────────────────────────────────────────────────────────────────
def clean_numeric(value):
    if pd.isna(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).replace('$', '').replace(',', '').replace(' ', '').strip()
    try:
        return float(cleaned)
    except Exception:
        return None


def get_report_type(t):
    if pd.isna(t):
        return 'Unknown'
    t = str(t)
    if 'Daily Positions' in t:
        return 'Daily Positions'
    if 'Repline' in t:
        return 'Repline'
    if 'Consolidated' in t:
        return 'Consolidated'
    if 'Realized IRR' in t:
        return 'Realized IRR'
    return 'Unknown'


def create_sql_match_key(title):
    if pd.isna(title):
        return None
    key = str(title).replace('Daily Positions', '').replace('Repline', '').replace('Consolidated', '').strip()
    return ' '.join(key.split())


# ── Tableau REST API ──────────────────────────────────────────────────────────
def tableau_signin():
    url = f"{TABLEAU_SERVER}/api/3.19/auth/signin"
    payload = {
        "credentials": {
            "personalAccessTokenName": TABLEAU_TOKEN_NAME,
            "personalAccessTokenSecret": TABLEAU_TOKEN_SECRET,
            "site": {"contentUrl": TABLEAU_SITE},
        }
    }
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    r = requests.post(url, json=payload, headers=headers)
    r.raise_for_status()
    data = r.json()
    token   = data["credentials"]["token"]
    site_id = data["credentials"]["site"]["id"]
    return token, site_id


def tableau_download_csv(token, site_id, view_path):
    # REST API contentUrl uses workbook/sheets/viewname format
    workbook, view_name = view_path.split("/", 1)
    content_url = f"{workbook}/sheets/{view_name}"
    headers = {"x-tableau-auth": token, "Accept": "application/json"}
    views_url = f"{TABLEAU_SERVER}/api/3.19/sites/{site_id}/views?filter=contentUrl:eq:{content_url}"
    r = requests.get(views_url, headers=headers)
    r.raise_for_status()
    views = r.json().get("views", {}).get("view", [])
    if not views:
        return None, f"View not found: {content_url}"
    view_id = views[0]["id"]
    csv_url = f"{TABLEAU_SERVER}/api/3.19/sites/{site_id}/views/{view_id}/data"
    r = requests.get(csv_url, headers={"x-tableau-auth": token})
    r.raise_for_status()
    return r.text, None


def tableau_signout(token):
    url = f"{TABLEAU_SERVER}/api/3.19/auth/signout"
    requests.post(url, headers={"x-tableau-auth": token})


# ── Core validation logic ─────────────────────────────────────────────────────
def run_validation(progress_bar, status_text):

    status_text.text("Signing in to Tableau...")
    token, site_id = tableau_signin()
    progress_bar.progress(5)

    # Phase 1: Download Tableau views
    status_text.text("Downloading Tableau validation views...")
    df_list, skipped = [], []
    for i, vp in enumerate(VIEW_PATHS):
        csv_str, err = tableau_download_csv(token, site_id, vp)
        if err or not csv_str:
            skipped.append(vp)
        else:
            try:
                df = pd.read_csv(io.StringIO(csv_str))
                if not df.empty:
                    df['source_file'] = vp
                    df_list.append(df)
                else:
                    skipped.append(vp)
            except Exception:
                skipped.append(vp)
        progress_bar.progress(5 + int(40 * (i + 1) / len(VIEW_PATHS)))

    tableau_signout(token)

    if not df_list:
        raise RuntimeError("No data retrieved from Tableau.")

    tableau_df = pd.concat(df_list, ignore_index=True)
    tableau_df = tableau_df.rename(columns={
        'Header': 'tableau_title',
        'report link': 'report_link',
        'Principal Balance': 'principal_balance',
    })
    tableau_df['report_type']   = tableau_df['tableau_title'].apply(get_report_type)
    tableau_df['sql_match_key'] = tableau_df['tableau_title'].apply(create_sql_match_key)

    # Phase 2: Redshift queries
    status_text.text("Querying Redshift for principal balances...")
    conn = psycopg2.connect(
        host=REDSHIFT_HOST, database='edwreplica',
        user=REDSHIFT_USER, password=REDSHIFT_PASS
    )
    sql_df     = pd.read_sql_query(PBAL_SQL, conn)
    progress_bar.progress(65)
    status_text.text("Running anomaly detection query...")
    anomaly_df = pd.read_sql_query(ANOMALY_SQL, conn)
    conn.close()
    progress_bar.progress(80)

    # Phase 3: Reconcile
    sql_df = sql_df.rename(columns={'title': 'sql_title', 'sum': 'sum_sql'})
    sql_df['sum_sql'] = sql_df['sum_sql'].apply(clean_numeric)
    tableau_df['sum_tableau'] = tableau_df['principal_balance'].apply(clean_numeric)
    tableau_df['sum_tableau'] = tableau_df['sum_tableau'].round(2)

    recon_df = pd.merge(sql_df, tableau_df, left_on='sql_title', right_on='sql_match_key', how='outer')

    auto_sql = sql_df.loc[sql_df['sql_title'] == 'Auto - Current Month End', 'sum_sql']
    pl_sql   = sql_df.loc[sql_df['sql_title'] == 'PL - Current Month End',   'sum_sql']
    if not auto_sql.empty and not pl_sql.empty:
        pl_consolidated_sum = (auto_sql.iloc[0] or 0) + (pl_sql.iloc[0] or 0)
        mask = recon_df['tableau_title'].str.contains('PL Consolidated', na=False)
        recon_df.loc[mask, 'sum_sql'] = pl_consolidated_sum

    recon_df['difference'] = recon_df['sum_sql'] - recon_df['sum_tableau']
    recon_df['status'] = 'Match'
    recon_df.loc[recon_df['difference'].abs() > 0.01, 'status'] = 'Mismatch'
    recon_df.loc[recon_df['sum_sql'].isna(),          'status'] = 'Missing in SQL'
    recon_df.loc[recon_df['sum_tableau'].isna(),      'status'] = 'Missing in Tableau'
    recon_df = recon_df[['sql_title', 'report_type', 'tableau_title', 'report_link',
                          'sum_sql', 'sum_tableau', 'difference', 'status']]
    recon_df = recon_df.sort_values(['sql_title', 'report_type'])

    # Phase 4: Anomaly
    anomaly_df['processing_date'] = pd.to_datetime(anomaly_df['processing_date']).dt.date
    for col in ['dod_pct_change', 'dod_rolling_mean', 'dod_rolling_stddev', 'dod_upper_bound', 'dod_lower_bound']:
        anomaly_df[col] = anomaly_df[col].round(6)

    me_anomaly_df = anomaly_df[anomaly_df['processing_date'] == MONTH_END_DATE].copy()
    trend_start   = MONTH_END_DATE - timedelta(days=60)
    trend_df      = anomaly_df[
        (anomaly_df['processing_date'] >= trend_start) &
        (anomaly_df['processing_date'] <= MONTH_END_DATE)
    ].copy()

    progress_bar.progress(90)
    status_text.text("Building Excel report...")

    # Phase 5: Excel
    recon_pass    = int((recon_df['status'] == 'Match').sum())
    recon_total   = len(recon_df)
    anomaly_pass  = int((me_anomaly_df['dod_alert'] == 0).sum()) if not me_anomaly_df.empty else 0
    anomaly_total = len(me_anomaly_df)

    summary_df = pd.DataFrame([
        {
            'Check': 'Tableau vs SQL Reconciliation',
            'Month End': str(MONTH_END_DATE),
            'Total': recon_total,
            'Pass': recon_pass,
            'Fail / Alert': recon_total - recon_pass,
            'Result': 'PASS' if recon_total == recon_pass else 'REVIEW NEEDED',
        },
        {
            'Check': 'DoD Balance Anomaly Detection',
            'Month End': str(MONTH_END_DATE),
            'Total': anomaly_total,
            'Pass': anomaly_pass,
            'Fail / Alert': anomaly_total - anomaly_pass,
            'Result': 'PASS' if anomaly_total > 0 and anomaly_pass == anomaly_total
                      else ('REVIEW NEEDED' if anomaly_total > 0 else 'NO DATA'),
        },
    ])

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine='openpyxl') as writer:
        summary_df.to_excel(writer, sheet_name='Summary', index=False)
        recon_df.to_excel(writer, sheet_name='Reconciliation', index=False)
        if not me_anomaly_df.empty:
            me_anomaly_df.to_excel(writer, sheet_name='Anomaly - Month End', index=False)
        trend_df.to_excel(writer, sheet_name='Anomaly - 60 Day Trend', index=False)
    buf.seek(0)

    progress_bar.progress(100)
    status_text.text("Done.")

    return {
        'recon_df': recon_df,
        'me_anomaly_df': me_anomaly_df,
        'summary_df': summary_df,
        'excel_bytes': buf.getvalue(),
        'recon_pass': recon_pass,
        'recon_total': recon_total,
        'anomaly_pass': anomaly_pass,
        'anomaly_total': anomaly_total,
        'skipped': skipped,
    }


# ── UI ────────────────────────────────────────────────────────────────────────
st.title("📊 Accounting Month-End Validation")
st.caption(f"Month-End Date: **{MONTH_END_DATE}**")

if st.button("▶  Run Validation", type="primary", use_container_width=True):
    progress_bar = st.progress(0)
    status_text  = st.empty()

    try:
        results = run_validation(progress_bar, status_text)
        status_text.empty()
        progress_bar.empty()
    except Exception as e:
        st.error(f"Validation failed: {e}")
        st.stop()

    # ── Status banner ─────────────────────────────────────────────────────────
    recon_ok   = results['recon_total'] > 0 and results['recon_pass'] == results['recon_total']
    anomaly_ok = results['anomaly_total'] > 0 and results['anomaly_pass'] == results['anomaly_total']
    overall_ok = recon_ok and anomaly_ok

    banner_color = "#1e7e34" if overall_ok else "#b02a37"
    banner_label = "✅  ALL CHECKS PASSED" if overall_ok else "🔴  REVIEW NEEDED"
    st.markdown(
        f"<div style='background:{banner_color};color:white;padding:16px 20px;"
        f"border-radius:8px;font-size:1.3rem;font-weight:700;text-align:center'>"
        f"{banner_label}</div>",
        unsafe_allow_html=True,
    )
    st.write("")

    # ── Two status cards ──────────────────────────────────────────────────────
    col1, col2 = st.columns(2)
    recon_icon   = "🟢" if recon_ok   else "🔴"
    anomaly_icon = "🟢" if anomaly_ok else ("🔴" if results['anomaly_total'] > 0 else "🟡")

    with col1:
        st.metric(
            label=f"{recon_icon}  Reconciliation",
            value=f"{results['recon_pass']} / {results['recon_total']} matched",
            delta="PASS" if recon_ok else f"{results['recon_total'] - results['recon_pass']} issues",
            delta_color="normal" if recon_ok else "inverse",
        )
    with col2:
        st.metric(
            label=f"{anomaly_icon}  DoD Anomaly Detection",
            value=f"{results['anomaly_pass']} / {results['anomaly_total']} products clear",
            delta="PASS" if anomaly_ok else f"{results['anomaly_total'] - results['anomaly_pass']} alerts",
            delta_color="normal" if anomaly_ok else "inverse",
        )

    # ── Issues table (only if problems exist) ─────────────────────────────────
    issues_df = results['recon_df'][results['recon_df']['status'] != 'Match']
    if not issues_df.empty:
        st.subheader("Reports Needing Review")
        st.dataframe(
            issues_df[['sql_title', 'report_type', 'tableau_title', 'sum_sql', 'sum_tableau', 'difference', 'status']],
            use_container_width=True,
            hide_index=True,
        )

    alert_rows = results['me_anomaly_df'][results['me_anomaly_df']['dod_alert'] == 1] if not results['me_anomaly_df'].empty else pd.DataFrame()
    if not alert_rows.empty:
        st.subheader("DoD Anomaly Alerts")
        st.dataframe(alert_rows, use_container_width=True, hide_index=True)

    # ── Download button ───────────────────────────────────────────────────────
    st.divider()
    st.download_button(
        label="⬇  Download Full Excel Report",
        data=results['excel_bytes'],
        file_name=f"ME_Validation_{MONTH_END_DATE}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )

    if results['skipped']:
        with st.expander(f"⚠️  {len(results['skipped'])} views skipped"):
            st.write(results['skipped'])
