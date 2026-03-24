"""
Policies Page — Browse all ingested HR policy documents.
"""
from __future__ import annotations
import streamlit as st
from styles import inject_css, page_header
from api_client import list_policies


def render():
    inject_css()
    page_header(
        "📋 Ingested Policies",
        "All HR policy documents indexed in the vector store.",
    )

    if st.button("🔄 Refresh", key="refresh_policies"):
        st.cache_data.clear()
        st.rerun()

    try:
        policies = list_policies()
    except Exception as exc:
        st.error(f"Could not load policies: {exc}")
        return

    if not policies:
        st.info(
            "No policies uploaded yet. Go to **Upload Policy** to add your first HR policy PDF.",
            icon="📭",
        )
        return

    # ── Summary metrics ───────────────────────────────────────────────────────
    unique_policies = list({p["base_name"] for p in policies})
    total_pages  = sum(p["page_count"] for p in policies)
    total_chunks = sum(p["chunk_count"] for p in policies)
    max_version  = max(p["version"] for p in policies) if policies else 0

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Unique Policies", len(unique_policies))
    m2.metric("Total Versions", len(policies))
    m3.metric("Total Pages", total_pages)
    m4.metric("Indexed Chunks", total_chunks)

    st.markdown("<br/>", unsafe_allow_html=True)

    # ── Group by base_name ────────────────────────────────────────────────────
    from collections import defaultdict
    grouped: dict[str, list] = defaultdict(list)
    for p in policies:
        grouped[p["base_name"]].append(p)

    for base_name, versions in sorted(grouped.items()):
        policy_title = base_name.replace("_", " ").title()
        latest       = max(versions, key=lambda x: x["version"])

        with st.expander(
            f"📄 {policy_title}  ·  {len(versions)} version(s)  ·  "
            f"Latest: v{latest['version']}  ·  {latest['page_count']} pages",
            expanded=False,
        ):
            for v in sorted(versions, key=lambda x: x["version"]):
                is_latest = v["version"] == latest["version"]
                badge = (
                    '<span class="version-badge">Latest</span>'
                    if is_latest
                    else f'<span class="pill pill-orange">v{v["version"]}</span>'
                )
                st.markdown(
                    f"""
<div style="background:#1A1F2E; border:1px solid #2A3045; border-radius:8px;
            padding:14px 18px; margin-bottom:10px;">
  <div style="display:flex; justify-content:space-between; align-items:center;">
    <div>
      <span class="policy-badge">{policy_title}</span> {badge}
      <span style="color:#8892A4; font-size:0.82rem; margin-left:10px;">
        {v['filename']}
      </span>
    </div>
    <div style="color:#8892A4; font-size:0.8rem;">
      Uploaded: {v['uploaded_at'][:10]}
    </div>
  </div>
  <div style="margin-top:10px; display:flex; gap:24px; color:#8892A4; font-size:0.85rem;">
    <span>📄 {v['page_count']} pages</span>
    <span>🔢 {v['chunk_count']} chunks</span>
    <span>🆔 <code style="color:#4F8EF7; font-size:0.78rem;">{v['id'][:8]}…</code></span>
  </div>
</div>""",
                    unsafe_allow_html=True,
                )
