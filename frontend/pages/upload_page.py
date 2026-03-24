"""
Upload Page — Upload HR policy PDFs with version detection feedback.
"""
from __future__ import annotations
import re
import streamlit as st
from styles import inject_css, page_header
from api_client import upload_policy

FILENAME_PATTERN = re.compile(r"^(?P<base>.+?)_v(?P<version>\d+)\.pdf$", re.IGNORECASE)


def _validate_filename(filename: str) -> tuple[bool, str, str, int]:
    """Returns (valid, error_msg, base_name, version)."""
    match = FILENAME_PATTERN.match(filename)
    if not match:
        return (
            False,
            f"❌ Filename `{filename}` is invalid.\n\n"
            "**Required format:** `policy_name_v1.pdf`\n\n"
            "**Examples:** `leave_policy_v1.pdf`, `health_check_v2.pdf`",
            "",
            0,
        )
    return True, "", match.group("base"), int(match.group("version"))


def render():
    inject_css()
    page_header(
        "📤 Upload HR Policy",
        "Upload policy PDFs in the format policy_name_v1.pdf — version bumps trigger automatic diff detection.",
    )

    # ── Format guide ─────────────────────────────────────────────────────────
    with st.expander("📌 Filename Format Guide", expanded=False):
        st.markdown("""
| Format | Example | Notes |
|--------|---------|-------|
| `<name>_v1.pdf` | `leave_policy_v1.pdf` | First version |
| `<name>_v2.pdf` | `leave_policy_v2.pdf` | Triggers diff vs v1 |
| `<name>_v3.pdf` | `office_hours_v3.pdf` | Triggers diff vs v2 |

**Policy name rules:**
- Use lowercase with underscores: `leave_policy`, `health_check`, `working_hours`
- No spaces or special characters in the filename
- Version numbers must be consecutive integers starting from 1

**On v2+ upload:**
- System computes diff against previous version
- Human-readable change summary is generated via AI
- Email notification is sent to the HR admin
        """)

    st.markdown("<br/>", unsafe_allow_html=True)

    # ── Upload area ───────────────────────────────────────────────────────────
    col_upload, col_info = st.columns([6, 4])

    with col_upload:
        st.markdown("### Upload Policy PDF(s)")
        uploaded_files = st.file_uploader(
            "Drop PDF files here",
            type=["pdf"],
            accept_multiple_files=True,
            help="Files must follow the naming convention: policy_name_vN.pdf",
            label_visibility="collapsed",
        )

        if uploaded_files:
            st.markdown(f"**{len(uploaded_files)} file(s) selected:**")

            # Preview validation before upload
            for f in uploaded_files:
                valid, err, base, version = _validate_filename(f.name)
                if valid:
                    st.markdown(
                        f'✅ `{f.name}` &nbsp;→&nbsp; '
                        f'<span class="policy-badge">{base.replace("_"," ").title()}</span>'
                        f'<span class="version-badge">v{version}</span>',
                        unsafe_allow_html=True,
                    )
                else:
                    st.markdown(f'⚠️ `{f.name}` — will be skipped (invalid name)', unsafe_allow_html=True)

            st.markdown("<br/>", unsafe_allow_html=True)

            if st.button("🚀 Upload All", type="primary", use_container_width=False):
                _do_upload(uploaded_files)

    with col_info:
        st.markdown("### What happens on upload?")
        st.markdown("""
<div style="background:#1A1F2E; border:1px solid #2A3045; border-radius:10px; padding:18px;">

**Step 1 — Parse**
PDF is parsed page-by-page. Tables are extracted separately for precise retrieval.

**Step 2 — Chunk & Embed**
Text is split into overlapping chunks, embedded with OpenAI, and stored in ChromaDB with rich metadata (policy name, version, page number, table flag).

**Step 3 — Version Check**
If v2+ is uploaded, the system compares against the previous version.

**Step 4 — Diff & Email**
AI generates a human-readable change summary and sends an email notification to HR admins.

</div>
        """, unsafe_allow_html=True)


def _do_upload(uploaded_files):
    results = []
    progress = st.progress(0, text="Uploading…")

    for i, f in enumerate(uploaded_files):
        valid, err, base, version = _validate_filename(f.name)
        if not valid:
            results.append({"filename": f.name, "status": "skipped", "reason": err})
            progress.progress((i + 1) / len(uploaded_files))
            continue

        try:
            progress.progress(
                (i + 0.3) / len(uploaded_files),
                text=f"Uploading {f.name}…",
            )
            data = upload_policy(f.read(), f.name)
            results.append({
                "filename": f.name,
                "status": "success",
                "data": data,
            })
        except Exception as exc:
            results.append({
                "filename": f.name,
                "status": "error",
                "reason": str(exc),
            })
        progress.progress((i + 1) / len(uploaded_files))

    progress.empty()
    _show_upload_results(results)


def _show_upload_results(results: list[dict]):
    st.markdown("---")
    st.markdown("### Upload Results")

    for r in results:
        if r["status"] == "success":
            data = r["data"]
            diff_msg = ""
            if data.get("diff_triggered"):
                diff_msg = (
                    "\n\n🔄 **Version change detected!** Diff analysis is running in the background. "
                    "An email notification will be sent shortly. Check the **Policy Changes** tab for the summary."
                )

            st.success(
                f"✅ **{r['filename']}** uploaded successfully\n\n"
                f"- Policy: **{data['base_name'].replace('_',' ').title()}** v{data['version']}\n"
                f"- Pages: {data['page_count']}\n"
                f"- Chunks indexed: {data['chunk_count']}"
                + diff_msg
            )

        elif r["status"] == "skipped":
            st.warning(f"⏭️ **{r['filename']}** skipped — {r['reason']}")

        else:
            st.error(f"❌ **{r['filename']}** failed — {r['reason']}")
