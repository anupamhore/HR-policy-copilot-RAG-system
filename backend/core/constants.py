import re

# Regex to parse policy filenames like leave_policy_v1.pdf
POLICY_FILENAME_PATTERN = re.compile(
    r"^(?P<base>.+?)_v(?P<version>\d+)\.pdf$", re.IGNORECASE
)

# ChromaDB collection name
CHROMA_COLLECTION_NAME = "hr_policies"

# Chunk settings
CHUNK_SIZE = 800
CHUNK_OVERLAP = 150

# Conversation
SUMMARY_THRESHOLD = 200          # messages before summarisation
SUMMARY_KEEP_RECENT = 20         # recent messages kept verbatim after summary

# Model names
GROQ_MODEL = "llama-3.3-70b-versatile"#"qwen/qwen3-32b"# 
OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"

# Retrieval
TOP_K_RETRIEVAL = 12  # Increased from 6 to get ~9,600 chars for better context
