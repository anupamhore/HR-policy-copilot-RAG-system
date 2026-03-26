# Policy Diff Accuracy Fix

## Problem Identified

The policy version comparison feature was not accurately detecting differences because:

1. **Lost Table Structure**: When diffs were generated, PDF tables were being completely discarded. The code reconstructed documents from text chunks only, leaving tables empty.
2. **Lost Page Structure**: All text from a document was being combined into a single page, destroying the original page layout and section structure.

3. **Example Issue**: When comparing your leave_policy_v1 vs v2:
   - ✅ Text changes (e.g., "26 calendar weeks" → "30 calendar weeks") might be detected
   - ❌ Table changes (e.g., "Additional Rule Leave Approval" added to privilege table) were NOT detected

## Root Cause

In `backend/api/upload.py`, the `_background_diff_with_chunks()` function was:

- Reconstructing ParsedDocument from ChromaDB text chunks only
- Putting all chunks into `pages[0].text` (destroying page structure)
- Initializing all table arrays as empty (destroying table structure)

## Solution Implemented

1. **Store Raw PDF Bytes**: Added `pdf_bytes` column to `PolicyDocument` model to store base64-encoded PDFs
2. **Direct PDF Parsing for Diffs**: Created new `_background_diff_with_pdf()` function that:
   - Retrieves the stored PDF bytes from database
   - Parses them with full fidelity (preserving tables, pages, structure)
   - Computes accurate diffs
   - Generates meaningful summaries

## Changes Made

### 1. Database Schema (`backend/db/models.py`)

- Added `pdf_bytes` column to store base64-encoded PDF bytes

### 2. Upload Endpoint (`backend/api/upload.py`)

- Imports: Added `base64` for encoding PDFs
- `upload_policy()`: Encodes and stores PDF bytes
- New `_background_diff_with_pdf()`: Accurate diff generation from stored PDFs

### 3. Migration Script (`migrations/add_pdf_bytes.sql`)

- SQL to add the new column to existing databases

## How to Apply

### Step 1: Apply Database Migration

If using PostgreSQL:

```bash
# Connect to your database and run:
psql -U <user> -d <database> -f migrations/add_pdf_bytes.sql
```

If using SQLite (via SQLAlchemy):
The column will be created automatically when you restart:

```bash
# The models.py change will trigger table update on next init_db() call
```

### Step 2: Restart Your Application

```bash
# Backend server will reinitialize with the new schema
python -m backend.main
```

### Step 3: Re-upload Policy Files (Important!)

To generate accurate diffs for your existing policies:

1. Delete old versions from the database (optional, for clean slate)
2. Re-upload all policy PDFs in order (v1, v2, v3, etc.)

The system will now:

- Store the raw PDF bytes
- Detect ALL changes: text, tables, structure
- Generate accurate diffs

## What Gets Better

### Before (with chunks):

```
Diff Summary:
• Leave policy v1 → v2
• Page count: 5 → 7
• (Tables lost, only text diffs)
```

### After (with PDF bytes):

```
Diff Summary:
• Leave policy v1 → v2
• Page count: 5 → 7
• Text changes: Maternity leave: 26 → 30 calendar weeks
• Table changes: New rule added to privilege leave table
• All relevant structural changes detected
```

## Backward Compatibility

- ✅ Existing diffs remain unchanged
- ✅ System continues to work with documents missing pdf_bytes
- ✅ Going forward, all new uploads use the accurate method
- ⚠️ Existing documents without pdf_bytes won't benefit until re-uploaded

## Performance Considerations

- PDF bytes are stored in database (moderate size increase)
- For typical HR policies (10-50 pages), base64-encoded size is small (~100KB-1MB per policy)
- Database storage is acceptable for this use case

---

**Summary**: Your policy diffs will now be accurate and comprehensive, detecting all meaningful changes including table modifications.
