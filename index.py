import asyncio, sys
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import os, socket, subprocess, time
import streamlit as st
import pandas as pd
from playwright.sync_api import sync_playwright

START_URL = ("https://eams.dwc.ca.gov/WebEnhancement/"
             "RequesterInformationCaptureScreen.jsp?logout=out")

COLUMNS = [
    "Lien Reservation Number", "EAMS Case Number", "Lien Filed Date",
    "Injury Date", "Next Hearing Date", "Lien Amount", "Lien Fee Status",
    "Lien Fee Payment Date", "Injured Worker Name", "Lien Claimant Name",
    "DWC Proceeding Status",
]

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]


class FieldNotFound(Exception):
    pass


# ---------------- Chrome helpers ----------------
def port_open(port=9222):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ensure_chrome():
    if port_open():
        return
    path = next((p for p in CHROME_PATHS if os.path.exists(p)), None)
    if not path:
        raise RuntimeError("Chrome ka path nahi mila. CHROME_PATHS mein apna path daalein.")
    subprocess.Popen([path, "--remote-debugging-port=9222",
                      r"--user-data-dir=C:\chrome-eams", START_URL])
    for _ in range(20):
        if port_open():
            return
        time.sleep(0.5)
    raise RuntimeError("Chrome debug mode mein shuru nahi hua. Pehle Chrome poora band karein.")


def get_page(p):
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    ctx = browser.contexts[0]
    eams = [pg for pg in ctx.pages if "eams.dwc.ca.gov" in pg.url]
    if not eams:
        raise RuntimeError("EAMS ka tab nahi mila. 'Chrome kholo' dabayein aur form bharein.")
    # Jis tab ka URL LienSearch ho usay tarjeeh do, warna aakhri EAMS tab
    page = next((pg for pg in eams if "LienSearch" in pg.url), eams[-1])
    page.set_default_timeout(20000)
    return page


# ---------------- Page helpers ----------------
def go_to_new_search(page):
    """Results page par ho to 'New Search' dabao."""
    btn = page.locator("#returnToSearchButton")
    if btn.count() > 0 and btn.first.is_visible():
        btn.first.click()
        page.wait_for_load_state("networkidle")


FIND_INPUT_JS = """
(kw) => {
  document.querySelectorAll('[data-eams]').forEach(e => e.removeAttribute('data-eams'));
  const inputs = Array.from(document.querySelectorAll(
      "input[type='text'], input:not([type])")).filter(e => e.offsetParent !== null);
  for (const el of inputs) {
    const t = ((el.id||'') + ' ' + (el.name||'') + ' ' + (el.placeholder||'')).toLowerCase();
    if (t.includes(kw)) { el.setAttribute('data-eams','1'); return true; }
  }
  for (const el of inputs) {
    const cell = el.closest('td, th, label, div');
    if (cell && cell.innerText.toLowerCase().includes(kw)) {
      el.setAttribute('data-eams','1'); return true;
    }
  }
  return false;
}
"""

EXTRACT_JS = """
() => {
  let best = [];
  for (const t of document.querySelectorAll('table')) {
    const rows = Array.from(t.querySelectorAll('tbody tr'))
      .map(tr => Array.from(tr.querySelectorAll('td'))
        .map(td => td.innerText.replace(/\\s+/g, ' ').trim()))
      .filter(r => r.length >= 8);
    if (rows.length > best.length) best = rows;
  }
  return best;
}
"""


def find_input(page, search_type):
    kw = "lien reservation" if search_type == "Lien Reservation" else "eams case"
    alt = "lien" if search_type == "Lien Reservation" else "case"
    for k in (kw, alt):
        if page.evaluate(FIND_INPUT_JS, k):
            return page.locator("[data-eams='1']").first
    return None


def dump_fields(page):
    rows = []
    for el in page.query_selector_all("input, select, textarea, button"):
        rows.append({"tag": el.evaluate("e => e.tagName"),
                     "name": el.get_attribute("name"),
                     "id": el.get_attribute("id"),
                     "type": el.get_attribute("type"),
                     "value": el.get_attribute("value"),
                     "visible": el.is_visible()})
    return pd.DataFrame(rows)


def click_search(page):
    """Sirf visible Search button dabao (hidden fields ignore)."""
    candidates = [
        "input[type='submit'][value='Search']:visible",
        "input[type='button'][value='Search']:visible",
        "button:text-is('Search'):visible",
        "input[value='Search' i]:visible",
        "button:has-text('Search'):visible",
    ]
    for sel in candidates:
        loc = page.locator(sel)
        if loc.count() > 0:
            loc.first.click()
            return
    raise RuntimeError("Visible 'Search' button nahi mila.")


def wait_for_results(page, timeout=25):
    """Results ki heading + data rows aane ka intezaar."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            has_heading = page.get_by_text("Lien Search Results").count() > 0
            has_rows = page.evaluate(EXTRACT_JS)
            if has_heading and has_rows:
                return True
        except Exception:
            pass  # page navigate ho raha hai
        time.sleep(0.5)
    return False


def extract_results(page):
    try:  # pagination se bachne ke liye sab rows dikhao
        sel = page.locator("select[name$='_length']").first
        opts = sel.locator("option").evaluate_all("els => els.map(e => e.value)")
        sel.select_option("100" if "100" in opts else opts[-1])
        page.wait_for_timeout(800)
    except Exception:
        pass

    rows = page.evaluate(EXTRACT_JS)
    if not rows:
        return pd.DataFrame()
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    cols = COLUMNS if width == len(COLUMNS) else [f"Col {i+1}" for i in range(width)]
    return pd.DataFrame(rows, columns=cols)


def search_one(page, number, search_type):
    """Return: (DataFrame, debug_info ya None)"""
    go_to_new_search(page)
    box = find_input(page, search_type)
    if box is None:
        raise FieldNotFound()
    box.fill(number)
    click_search(page)
    page.wait_for_load_state("networkidle")

    if wait_for_results(page):
        time.sleep(1)  # DataTables ko render hone do
        return extract_results(page), None

    # Result nahi mila: wajah dikhane ke liye page ka text + screenshot
    try:
        text = page.inner_text("body")[:800]
    except Exception:
        text = ""
    return pd.DataFrame(), {"url": page.url, "text": text,
                            "shot": page.screenshot(full_page=True)}


# ======================= DASHBOARD =======================
st.set_page_config(page_title="EAMS Dashboard", layout="wide")
st.title("EAMS Lien Reservation & Case Dashboard")

if "history" not in st.session_state:
    st.session_state.history = pd.DataFrame()

with st.sidebar:
    st.header("Session")
    if st.button("1) Chrome kholo"):
        try:
            ensure_chrome()
            st.success("Chrome khul gaya.")
        except Exception as e:
            st.error(str(e))
    st.caption("2) Chrome mein requester form bharein, Next dabayein.\n\n"
               "3) Chrome minimize karein, yahan wapas aayein.")
    pad = st.checkbox("Lien number 10 digit tak 0 se bharo", value=True)

search_type = st.radio("Search type", ["Lien Reservation", "EAMS Case"], horizontal=True)
numbers_text = st.text_area("Number(s) enter karein (har line mein ek)", height=120)

if st.button("Search", type="primary"):
    numbers = [n.strip() for n in numbers_text.splitlines() if n.strip()]
    if not numbers:
        st.warning("Number enter karein.")
    else:
        try:
            with sync_playwright() as p:
                page = get_page(p)
                bar = st.progress(0)
                for i, num in enumerate(numbers, 1):
                    q = num.zfill(10) if (pad and search_type == "Lien Reservation"
                                          and num.isdigit()) else num
                    with st.spinner(f"{q} search ho raha hai..."):
                        df, info = search_one(page, q, search_type)
                    st.subheader(f"{search_type}: {q}")
                    if df.empty:
                        st.info("Koi result nahi mila.")
                        if info:
                            with st.expander("Details (mujhe bhej dein agar data aana chahiye tha)"):
                                st.write(info["url"])
                                st.image(info["shot"])
                                st.text(info["text"])
                    else:
                        df.insert(0, "Searched", q)
                        st.dataframe(df, use_container_width=True, hide_index=True)
                        st.session_state.history = pd.concat(
                            [st.session_state.history, df], ignore_index=True
                        ).drop_duplicates()
                    bar.progress(i / len(numbers))
                    time.sleep(3)
        except FieldNotFound:
            st.error("Search box nahi mila. Chrome mein Lien Search page khula hona chahiye.")
            with st.expander("Technical details (mujhe bhej dein)"):
                try:
                    with sync_playwright() as p:
                        pg = get_page(p)
                        st.write(pg.url)
                        st.image(pg.screenshot(full_page=True))
                        st.dataframe(dump_fields(pg), use_container_width=True)
                except Exception as e2:
                    st.write(str(e2))
        except Exception as e:
            st.error(f"Error: {e}")

# ---------------- Summary + download ----------------
h = st.session_state.history
if not h.empty:
    st.divider()
    st.header("Saare results")
    c1, c2, c3 = st.columns(3)
    c1.metric("Total records", len(h))
    if "Lien Amount" in h.columns:
        amt = pd.to_numeric(h["Lien Amount"].str.replace(r"[^0-9.]", "", regex=True),
                            errors="coerce")
        c2.metric("Total Lien Amount", f"${amt.sum():,.2f}")
    if "Lien Fee Status" in h.columns:
        c3.metric("PAID", int((h["Lien Fee Status"].str.upper() == "PAID").sum()))
    st.dataframe(h, use_container_width=True, hide_index=True)
    st.download_button("CSV download", h.to_csv(index=False).encode("utf-8"),
                       "eams_results.csv", "text/csv")
    if st.button("History saaf karein"):
        st.session_state.history = pd.DataFrame()
        st.rerun()