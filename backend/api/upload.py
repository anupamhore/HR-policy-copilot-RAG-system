"""
/api/upload  – Upload HR policy PDFs
/api/policies – List ingested policies
/api/diffs   – List policy diffs
/api/diffs/{base_name}/meaningful – Meaningful changes only
"""
from __future__ import annotations

import base64
import json
import logging

from core.constants import POLICY_FILENAME_PATTERN
from db.models import PolicyDiff, PolicyDocument, get_session
from fastapi import (APIRouter, BackgroundTasks, Depends, File, HTTPException,
                     UploadFile)
from services.change_analysis import analyze_changes
from services.diff_service import (StructuredDiff, build_diff_prompt,
                                   compute_diff)
from services.email_service import send_policy_change_email
from services.pdf_parser import parse_pdf
from services.vector_store import get_latest_version_in_store, ingest_document
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["upload"])


# ─── Background: generate diff summary via Groq then email ────────────────────

def _process_diff_and_email(
    old_doc_bytes: bytes,
    new_doc_bytes: bytes,
    old_filename: str,
    new_filename: str,
    base_name: str,
    old_version: int,
    new_version: int,
    old_doc_id: str,
    new_doc_id: str,
    db_session_factory,
):
    """
    Runs in background:
    1. Compute structured diff
    2. Generate human-readable summary via Groq
    3. Save PolicyDiff to Postgres
    4. Send email notification
    """
    from core.config import get_settings
    from core.constants import GROQ_MODEL
    from langchain_core.messages import HumanMessage
    from langchain_groq import ChatGroq
    from services.pdf_parser import parse_pdf as _parse

    settings = get_settings()

    old_parsed = _parse(old_doc_bytes, old_filename)
    new_parsed = _parse(new_doc_bytes, new_filename)

    diff = compute_diff(old_parsed, new_parsed, base_name, old_version, new_version)

    if not diff.has_changes:
        logger.info("No changes detected for %s v%s→v%s", base_name, old_version, new_version)
        return

    # Generate human-readable summary via Groq
    llm = ChatGroq(
        model=GROQ_MODEL,
        api_key=settings.groq_api_key,
        temperature=0.2,
        max_tokens=1200,
    )
    prompt = build_diff_prompt(diff)
    try:
        resp = llm.invoke([HumanMessage(content=prompt)])
        diff_summary = resp.content.strip()
    except Exception as exc:
        logger.error("LLM diff summary failed: %s", exc)
        diff_summary = "Policy changes detected — please review the new version manually."

    # Persist to DB
    db = db_session_factory()
    try:
        policy_diff = PolicyDiff(
            base_name=base_name,
            old_version=old_version,
            new_version=new_version,
            old_doc_id=old_doc_id,
            new_doc_id=new_doc_id,
            diff_summary=diff_summary,
            diff_detail=diff.to_dict(),
            page_count_old=diff.old_page_count,
            page_count_new=diff.new_page_count,
        )
        db.add(policy_diff)
        db.commit()
        diff_id = policy_diff.id

        # Send email
        email_ok = send_policy_change_email(base_name, old_version, new_version, diff_summary)
        if email_ok:
            policy_diff.email_sent = True
            db.commit()

        logger.info("Diff saved (id=%s), email_sent=%s", diff_id, email_ok)
    finally:
        db.close()


# ─── Upload endpoint ──────────────────────────────────────────────────────────

@router.post("/upload")
async def upload_policy(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_session),
):
    filename = file.filename or ""
    match = POLICY_FILENAME_PATTERN.match(filename)
    if not match:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid filename '{filename}'. "
                "Expected format: <policy_name>_v<N>.pdf (e.g. leave_policy_v1.pdf)"
            ),
        )

    base_name = match.group("base")
    version = int(match.group("version"))
    file_bytes = await file.read()

    # Parse the new document
    parsed = parse_pdf(file_bytes, filename)

    # Encode PDF bytes as base64 for storage
    pdf_bytes_b64 = base64.b64encode(file_bytes).decode('utf-8')

    # Save to DB
    doc = PolicyDocument(
        base_name=base_name,
        version=version,
        filename=filename,
        page_count=parsed.page_count,
        char_count=parsed.char_count,
        chunk_count=0,  # updated after ingestion
        pdf_bytes=pdf_bytes_b64,  # Store raw PDF for diffs
        metadata_json={"version": version, "base_name": base_name},
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    # Ingest into ChromaDB
    chunk_count = ingest_document(parsed, base_name, version, doc.id)
    doc.chunk_count = chunk_count
    db.commit()

    # Check for previous version
    prev_doc = (
        db.query(PolicyDocument)
        .filter(
            PolicyDocument.base_name == base_name,
            PolicyDocument.version == version - 1,
        )
        .first()
    )

    triggered_diff = False
    if prev_doc and version > 1:
        logger.info(
            "Version bump detected: %s v%s → v%s. Scheduling diff.",
            base_name, prev_doc.version, version,
        )
        from db.models import _SessionLocal
        background_tasks.add_task(
            _background_diff_with_pdf,
            base_name=base_name,
            old_version=prev_doc.version,
            new_version=version,
            old_doc_id=prev_doc.id,
            new_doc_id=doc.id,
            old_page_count=prev_doc.page_count,
            new_page_count=parsed.page_count,
            db_session_factory=_SessionLocal,
        )
        triggered_diff = True

    return {
        "message": "Policy uploaded successfully",
        "filename": filename,
        "base_name": base_name,
        "version": version,
        "page_count": parsed.page_count,
        "chunk_count": chunk_count,
        "diff_triggered": triggered_diff,
    }


def _background_diff_with_pdf(
    old_doc_id: str,
    new_doc_id: str,
    base_name: str,
    old_version: int,
    new_version: int,
    old_page_count: int,
    new_page_count: int,
    db_session_factory,
):
    """
    Background diff using stored PDF bytes.
    1. Fetch PolicyDocument records from DB
    2. Decode base64 PDF bytes
    3. Parse both PDFs fully (preserving tables and structure)
    4. Compute structured diff
    5. Generate summary via Groq
    6. Save to PolicyDiff and send email
    """
    from core.config import get_settings
    from core.constants import GROQ_MODEL
    from langchain_core.messages import HumanMessage
    from langchain_groq import ChatGroq

    settings = get_settings()
    db = db_session_factory()
    
    try:
        # Fetch both documents
        old_doc = db.query(PolicyDocument).filter(PolicyDocument.id == old_doc_id).first()
        new_doc = db.query(PolicyDocument).filter(PolicyDocument.id == new_doc_id).first()
        
        if not old_doc or not old_doc.pdf_bytes:
            logger.error("Old document %s not found or has no pdf_bytes", old_doc_id)
            return
        if not new_doc or not new_doc.pdf_bytes:
            logger.error("New document %s not found or has no pdf_bytes", new_doc_id)
            return
        
        # Decode PDF bytes from base64
        try:
            old_bytes = base64.b64decode(old_doc.pdf_bytes)
            new_bytes = base64.b64decode(new_doc.pdf_bytes)
        except Exception as exc:
            logger.error("Failed to decode PDF bytes: %s", exc)
            return
        
        # Parse both PDFs with full fidelity (tables preserved)
        old_parsed = parse_pdf(old_bytes, old_doc.filename)
        new_parsed = parse_pdf(new_bytes, new_doc.filename)
        
        # Compute diff
        diff = compute_diff(old_parsed, new_parsed, base_name, old_version, new_version)
        
        if not diff.has_changes:
            logger.info("No changes detected for %s v%s→v%s", base_name, old_version, new_version)
            return
        
        # Generate human-readable summary via Groq
        llm = ChatGroq(
            model=GROQ_MODEL,
            api_key=settings.groq_api_key,
            temperature=0.2,
            max_tokens=1200,
        )
        prompt = build_diff_prompt(diff)
        try:
            resp = llm.invoke([HumanMessage(content=prompt)])
            diff_summary = resp.content.strip()
        except Exception as exc:
            logger.error("LLM diff summary failed: %s", exc)
            diff_summary = "Policy changes detected — please review the new version manually."
        
        # Persist to DB
        policy_diff = PolicyDiff(
            base_name=base_name,
            old_version=old_version,
            new_version=new_version,
            old_doc_id=old_doc_id,
            new_doc_id=new_doc_id,
            diff_summary=diff_summary,
            diff_detail=diff.to_dict(),
            page_count_old=diff.old_page_count,
            page_count_new=diff.new_page_count,
        )
        db.add(policy_diff)
        db.commit()
        diff_id = policy_diff.id
        
        # Send email
        email_ok = send_policy_change_email(base_name, old_version, new_version, diff_summary)
        if email_ok:
            policy_diff.email_sent = True
            db.commit()
        
        logger.info("Diff computed successfully (id=%s), email_sent=%s", diff_id, email_ok)
    except Exception as exc:
        logger.error("Background diff task failed: %s", exc)
    finally:
        db.close()


def _background_diff_with_chunks(
    base_name: str,
    old_version: int,
    new_version: int,
    old_doc_id: str,
    new_doc_id: str,
    old_page_count: int,
    new_page_count: int,
    db_session_factory,
):
    """
    Background diff using ChromaDB stored chunks (avoids re-storing raw bytes).
    Builds mock ParsedDocument from chunks, then diffs.
    """
    from core.config import get_settings
    from core.constants import GROQ_MODEL
    from langchain_core.messages import HumanMessage
    from langchain_groq import ChatGroq
    from services.diff_service import build_diff_prompt, compute_diff
    from services.pdf_parser import PageContent, ParsedDocument
    from services.vector_store import fetch_chunks_for_version

    settings = get_settings()

    # Reconstruct ParsedDocument from stored chunks
    def _reconstruct(version, page_count, filename):
        chunks = fetch_chunks_for_version(base_name, version)
        # Map chunks to pages (best-effort)
        pages = [PageContent(page_number=i + 1, text="", tables=[]) for i in range(page_count)]
        for chunk in chunks:
            pages[0].text += chunk + "\n\n"
        return ParsedDocument(
            filename=filename,
            pages=pages,
            page_count=page_count,
            char_count=sum(len(c) for c in chunks),
        )

    old_parsed = _reconstruct(old_version, old_page_count, f"{base_name}_v{old_version}.pdf")
    new_parsed = _reconstruct(new_version, new_page_count, f"{base_name}_v{new_version}.pdf")

    diff = compute_diff(old_parsed, new_parsed, base_name, old_version, new_version)

    if not diff.has_changes:
        logger.info("No changes in chunk-based diff for %s", base_name)
        return

    llm = ChatGroq(
        model=GROQ_MODEL,
        api_key=settings.groq_api_key,
        temperature=0.2,
        max_tokens=1200,
    )
    try:
        resp = llm.invoke([HumanMessage(content=build_diff_prompt(diff))])
        diff_summary = resp.content.strip()
    except Exception as exc:
        logger.error("Groq diff summary error: %s", exc)
        diff_summary = "Policy changes detected — please review the new version."

    db = db_session_factory()
    try:
        policy_diff = PolicyDiff(
            base_name=base_name,
            old_version=old_version,
            new_version=new_version,
            old_doc_id=old_doc_id,
            new_doc_id=new_doc_id,
            diff_summary=diff_summary,
            diff_detail=diff.to_dict(),
            page_count_old=old_page_count,
            page_count_new=new_page_count,
        )
        db.add(policy_diff)
        db.commit()

        email_ok = send_policy_change_email(base_name, old_version, new_version, diff_summary)
        if email_ok:
            policy_diff.email_sent = True
            db.commit()
    finally:
        db.close()


# ─── List policies ────────────────────────────────────────────────────────────

@router.get("/policies")
def list_policies(db: Session = Depends(get_session)):
    docs = db.query(PolicyDocument).order_by(
        PolicyDocument.base_name, PolicyDocument.version
    ).all()
    return [
        {
            "id": d.id,
            "base_name": d.base_name,
            "policy_name": d.base_name.replace("_", " ").title(),
            "version": d.version,
            "filename": d.filename,
            "page_count": d.page_count,
            "chunk_count": d.chunk_count,
            "uploaded_at": d.uploaded_at.isoformat(),
        }
        for d in docs
    ]


# ─── List diffs ───────────────────────────────────────────────────────────────

@router.get("/diffs")
def list_diffs(db: Session = Depends(get_session)):
    diffs = db.query(PolicyDiff).order_by(PolicyDiff.created_at.desc()).all()
    return [
        {
            "id": d.id,
            "base_name": d.base_name,
            "policy_name": d.base_name.replace("_", " ").title(),
            "old_version": d.old_version,
            "new_version": d.new_version,
            "diff_summary": d.diff_summary,
            "page_count_old": d.page_count_old,
            "page_count_new": d.page_count_new,
            "email_sent": d.email_sent,
            "created_at": d.created_at.isoformat(),
        }
        for d in diffs
    ]


@router.get("/diffs/{base_name}/latest")
def get_latest_diff(base_name: str, db: Session = Depends(get_session)):
    diff = (
        db.query(PolicyDiff)
        .filter(PolicyDiff.base_name == base_name)
        .order_by(PolicyDiff.created_at.desc())
        .first()
    )
    if not diff:
        raise HTTPException(status_code=404, detail="No diff found for this policy")
    return {
        "base_name": diff.base_name,
        "policy_name": diff.base_name.replace("_", " ").title(),
        "old_version": diff.old_version,
        "new_version": diff.new_version,
        "diff_summary": diff.diff_summary,
        "page_count_old": diff.page_count_old,
        "page_count_new": diff.page_count_new,
        "email_sent": diff.email_sent,
        "created_at": diff.created_at.isoformat(),
    }


@router.get("/diffs/{base_name}/meaningful")
def get_meaningful_changes(base_name: str, db: Session = Depends(get_session)):
    """
    Get MEANINGFUL policy changes for a given policy base name.
    Filters out formatting noise, returns only changes that impact employees/HR.
    Used by UI and RAG for showing what actually changed in a policy.
    """
    diff = (
        db.query(PolicyDiff)
        .filter(PolicyDiff.base_name == base_name)
        .order_by(PolicyDiff.created_at.desc())
        .first()
    )
    if not diff:
        raise HTTPException(status_code=404, detail="No diff found for this policy")
    
    # Reconstruct StructuredDiff from stored JSON
    try:
        diff_data = json.loads(diff.diff_data) if isinstance(diff.diff_data, str) else diff.diff_data
        structured_diff = StructuredDiff(**diff_data)
    except Exception as e:
        logger.error(f"Failed to parse stored diff for {base_name}: {e}")
        raise HTTPException(status_code=500, detail="Failed to parse stored diff")
    
    # Analyze for meaningful changes
    analysis = analyze_changes(structured_diff)
    
    return {
        "base_name": diff.base_name,
        "policy_name": diff.base_name.replace("_", " ").title(),
        "old_version": diff.old_version,
        "new_version": diff.new_version,
        "has_meaningful_changes": analysis.has_changes(),
        "summary": analysis.get_summary_for_chat(),
        "detailed_summary": analysis.get_detailed_summary(),
        "impact_data": analysis.get_impact_for_ui(),
        "created_at": diff.created_at.isoformat(),
    }
