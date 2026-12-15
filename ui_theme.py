"""Shared presentation helpers for the dashboard pages.

Presentation only: nothing here reads or changes incident data. Most of the
look comes from ``.streamlit/config.toml``; ``_CSS`` covers what the theme
options cannot do.

Log lines and LLM output are untrusted. The only HTML sent to the browser is
the constant ``_CSS`` below. Everything else goes through Streamlit's markdown
(which shows HTML as text), never ``unsafe_allow_html``.
"""

from __future__ import annotations

import re

import streamlit as st
from streamlit.errors import StreamlitAPIException

SEVERITY_TONES = {"Low": "gray", "Medium": "yellow", "High": "orange", "Critical": "red"}
STATUS_TONES = {
    "Active": "red", "Acknowledged": "orange", "Investigating": "blue",
    "Mitigated": "yellow", "Resolved": "green", "Recovered": "green",
}
CONFIDENCE_TONES = {"High": "green", "Medium": "yellow", "Low": "gray"}

PAGES = (
    ("app.py", "Workspace", ":material/monitoring:"),
    ("pages/1_Evaluation.py", "Evaluation", ":material/fact_check:"),
    ("pages/2_Analytics.py", "Analytics", ":material/bar_chart:"),
)

# Constant text: never format values into it.
_CSS = """
<style>
.block-container { max-width: 1320px; padding-top: 2.75rem; padding-bottom: 4rem; }
h1, h2, h3 { letter-spacing: -0.015em; }
[data-testid="stMetric"] { border-top: 1px solid #E4E4DF; padding-top: 0.6rem; }
[data-testid="stMetricLabel"] p { color: #62646A; font-size: 0.8rem; }
[data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
[data-testid="stAlertContainer"] { padding: 0.7rem 0.9rem; }
/* Streamlit reserves a blank last line under each code block. */
[data-testid="stCode"] pre { padding-bottom: 0.75rem; padding-top: 0.75rem; }
.st-key-page_header { border-bottom: 1px solid #E4E4DF; padding-bottom: 1rem; }
[class*="st-key-sign_in_gate"] { max-width: 440px; margin: 8vh auto 0; }

.stMultiSelect [data-tag] { background: #EBEFFF; color: #1B3FC4; }
.stMultiSelect [data-tag] button { color: #1B3FC4; }

/* Incident list: full-width rows; the selected one is tinted, not filled. */
[class*="st-key-select_incident_"] button {
  justify-content: flex-start; text-align: left; border-color: transparent;
  background: transparent; padding: 0.6rem 0.7rem; color: #1C1D20; }
[class*="st-key-select_incident_"] button > div { justify-content: flex-start; text-align: left; }
[class*="st-key-select_incident_"] button p { line-height: 1.65; }
[class*="st-key-select_incident_"] button:hover { background: #F3F3F0; color: #1C1D20; }
[class*="st-key-select_incident_"] button[kind="primary"] {
  background: #EBEFFF; border-color: #C9D4FF; box-shadow: inset 3px 0 0 #1F4FFF; }

.st-key-incident_list { max-height: 820px; overflow-y: auto; }
.st-key-incident_list > * { flex-shrink: 0; }

/* List beside detail on wide screens, stacked when there is no room. */
@media (max-width: 1100px) {
  .st-key-incident_list { max-height: 330px; }
  .st-key-incident_columns > [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"],
  .st-key-incident_columns > [data-testid="stHorizontalBlock"] { flex-direction: column; }
  .st-key-incident_columns > [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"],
  .st-key-incident_columns > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
    width: 100%; flex: 1 1 auto; min-width: 0; }
}

/* Phones: clear the fixed toolbar, two metrics per row, no empty columns. */
@media (max-width: 640px) {
  .block-container { padding-top: 4.25rem; }
  [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"])
    > [data-testid="stColumn"] { min-width: calc(50% - 1rem); flex: 1 1 calc(50% - 1rem); }
  [data-testid="stColumn"]:not(:has([data-testid="stElementContainer"])) { display: none; }
}
</style>
"""

_MARKDOWN_SPECIALS = re.compile(r"([\\`*_\[\]()#~$:<>|!])")


def apply_theme() -> None:
    """Add the small stylesheet. Call after ``st.set_page_config``."""
    st.html(_CSS)


def escape(text) -> str:
    """Untrusted text as literal characters inside markdown (one line)."""
    return _MARKDOWN_SPECIALS.sub(r"\\\1", " ".join(str(text).split()))


def prose(text) -> str:
    """Untrusted prose: keeps simple markdown such as `code`, but never loads
    an image, which would make the viewer's browser call an address chosen by
    a log line or by the model."""
    return str(text).replace("![", "!\\[")


def mono(text) -> str:
    """Inline monospace metadata; backticks cannot break out of it."""
    return "`" + (" ".join(str(text).split()).replace("`", "'") or "n/a") + "`"


def timestamp(value) -> str:
    """Stored ISO time to the second, monospace (``n/a`` when missing)."""
    return mono(str(value or "")[:19].replace("T", " "))


def log_block(lines) -> None:
    """Log lines or an excerpt as literal text, wrapped so nothing is cut off.
    Separate lines get a blank line between them, because long ones wrap."""
    text = lines if isinstance(lines, str) else "\n\n".join(map(str, lines))
    st.code(text, language="text", wrap_lines=True)


def bullets(items) -> None:
    """One compact list. Items are markdown and must be single-line."""
    items = list(items)
    if items:
        st.markdown("\n".join(f"- {item}" for item in items))


def badge(text, tone: str = "gray") -> str:
    """Markdown for a small label."""
    return f":{tone}-badge[{escape(text)}]"


def severity_badge(severity) -> str:
    return badge(severity, SEVERITY_TONES.get(severity, "gray"))


def status_badge(status) -> str:
    return badge(status, STATUS_TONES.get(status, "gray"))


def field_grid(fields: list[tuple[str, str]], columns: int = 3) -> None:
    """Label/value pairs. Values are markdown: pass ``mono()``, ``escape()``
    or a badge for anything that came from logs, users or the model."""
    for start in range(0, len(fields), columns):
        row = st.columns(columns, gap="medium")
        for col, (label, value) in zip(row, fields[start:start + columns]):
            col.markdown(f":gray[:small[{label}]]  \n{value}")


def page_header(title: str, description: str) -> None:
    with st.container(key="page_header", gap="small"):
        st.markdown(badge("Simulated environment", "blue"))
        st.title(title)
        st.caption(description)


def render_navigation() -> None:
    """Sidebar links between pages. Links never grant access: every page
    still calls ``require_dashboard_access`` itself."""
    with st.sidebar.container(key="workspace_navigation", gap="small"):
        st.markdown("**Incident Copilot**")
        for path, label, icon in PAGES:
            try:
                st.page_link(path, label=label, icon=icon, width="stretch")
            except StreamlitAPIException:
                # A page file was started directly instead of app.py.
                continue
