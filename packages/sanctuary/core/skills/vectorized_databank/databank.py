import os
import json
import time
import requests
import numpy as np
from bs4 import BeautifulSoup

def get_embedding_model():
    """Return the single process-wide thread-safe SentenceTransformer adapter."""
    from sanctuary.utils.semantic_scorer import get_shared_embedding_model

    model = get_shared_embedding_model(local_files_only=True)
    if model is None:
        model = get_shared_embedding_model(local_files_only=False)
    return model


class DataBankManager:
    def __init__(self, db_dir=None):
        if db_dir is None:
            # Go up 3 levels to get from core/skills/vectorized_databank to core
            base_core = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from sanctuary.runners.program import get_active_program
            active_program = get_active_program()
            db_dir = os.path.join(base_core, "programs", active_program)
        
        self.db_path = os.path.join(db_dir, "databank.json")
        prog_name = os.path.basename(os.path.normpath(db_dir))
        if os.path.isdir(db_dir) and (prog_name == "sebile" or os.path.isfile(os.path.join(db_dir, f"{prog_name}.json"))):
            self._init_db()

    def _init_db(self):
        if not os.path.exists(self.db_path):
            from shell.vault.social_vault import VaultLockedError

            try:
                self._save_data(self.db_path, {"documents": [], "chunks": []})
            except VaultLockedError:
                pass

    def _load_data(self, path):
        from sanctuary.utils.session_data import read_session_data
        from shell.vault.social_vault import VaultLockedError

        try:
            if os.path.exists(path):
                return read_session_data(path)
        except VaultLockedError:
            raise
        except Exception as e:
            print(f"Error loading JSON file at {path}: {e}")
        return {"documents": [], "chunks": []}

    def _save_data(self, path, data):
        from sanctuary.utils.session_data import write_session_data
        from shell.vault.social_vault import VaultLockedError

        try:
            parent_dir = os.path.dirname(os.path.abspath(path))
            prog_name = os.path.basename(parent_dir)
            if not os.path.isdir(parent_dir) or (prog_name != "sebile" and not os.path.isfile(os.path.join(parent_dir, f"{prog_name}.json"))):
                return
            write_session_data(path, data)
        except VaultLockedError:
            raise
        except Exception as e:
            print(f"Error saving JSON file to {path}: {e}")

    def clean_html(self, html_content: str) -> str:
        """Parses HTML and extracts clean readable text, removing boilerplate markup."""
        soup = BeautifulSoup(html_content, 'html.parser')

        raw_title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if raw_title:
            for suffix in (" - Google Docs", " – Google Docs"):
                if raw_title.endswith(suffix):
                    raw_title = raw_title[: -len(suffix)].strip()
            self._last_scraped_title = raw_title

        for element in soup(["script", "style", "nav", "header", "footer", "form", "noscript", "aside"]):
            element.decompose()

        # Google Docs published (/pub) pages put the actual document inside #contents
        # while #header / #footer carry "Published using Google Docs / Report abuse" boilerplate.
        gdoc_contents = soup.find(id="contents")
        root = gdoc_contents if gdoc_contents is not None else soup

        block_texts = []
        for blk in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre"]):
            line = " ".join(blk.get_text(separator=" ").split()).strip()
            if line:
                block_texts.append(line)

        if block_texts:
            return "\n\n".join(block_texts)

        text = root.get_text(separator=" ")
        lines = (line.strip() for line in text.splitlines())
        chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
        clean_text = "\n".join(chunk for chunk in chunks if chunk)

        return clean_text

    def scrape_url(self, url: str) -> str:
        """Fetches a webpage locally first, escalating to Cloud `/v1/tools/crawl/scrape` when JS/blocked."""
        import re
        from shell.utils.url_privacy import strip_tracking_params

        self._last_scraped_title = ""
        clean_url = strip_tracking_params(url)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }

        # Direct Google Docs share/edit links (/document/d/<ID>/edit) serve a JS editor shell;
        # fetch their plain-text export endpoint first and grab the HTML title if available.
        gdoc_match = re.match(r"^https?://docs\.google\.com/document/d/(?!e/)([a-zA-Z0-9_-]+)", clean_url)
        if gdoc_match:
            doc_id = gdoc_match.group(1)
            try:
                html_res = requests.get(clean_url, headers=headers, timeout=10)
                if html_res.status_code == 200:
                    self.clean_html(html_res.text)
            except Exception:
                pass
            try:
                txt_res = requests.get(
                    f"https://docs.google.com/document/d/{doc_id}/export?format=txt",
                    headers=headers,
                    timeout=12,
                )
                if txt_res.status_code == 200 and len(txt_res.text.strip()) >= 40:
                    return txt_res.text.lstrip("\ufeff").strip()
            except Exception:
                pass

        static_text = ""
        try:
            res = requests.get(clean_url, headers=headers, timeout=12)
            if res.status_code == 200:
                static_text = self.clean_html(res.text)
        except Exception as local_err:
            static_text = ""
            last_err = local_err
        else:
            last_err = None

        if len(static_text.strip()) >= 240:
            return static_text

        try:
            from sanctuary.core import v1_client

            cloud_md = v1_client.scrape_markdown(clean_url)
            if cloud_md:
                return cloud_md
        except Exception:
            pass

        if static_text.strip():
            return static_text
        if last_err is not None:
            raise last_err
        raise RuntimeError(f"Could not extract readable content from {clean_url}")

    def extract_pdf_text(self, file_path: str) -> str:
        """Tries to extract text from a PDF file using pypdf."""
        try:
            import pypdf
            reader = pypdf.PdfReader(file_path)
            text_parts = []
            for page in reader.pages:
                t = page.extract_text()
                if t:
                    text_parts.append(t)
            return "\n\n".join(text_parts)
        except ImportError:
            raise ImportError("The 'pypdf' package is required to parse PDF uploads. Please install it with 'pip install pypdf'.")

    def chunk_text(self, text: str, chunk_size: int = 500, overlap: int = 50) -> list:
        """Splits text into chunks of clean sentences/lines with rolling overlap."""
        if not text:
            return []
            
        paragraphs = text.split('\n\n')
        chunks = []
        current_chunk = []
        current_length = 0
        
        for para in paragraphs:
            para = para.strip()
            if not para:
                continue
                
            if len(para) > chunk_size:
                sentences = para.replace('. ', '.\n').split('\n')
                for sent in sentences:
                    sent = sent.strip()
                    if not sent:
                        continue
                    if current_length + len(sent) > chunk_size and current_chunk:
                        chunks.append(" ".join(current_chunk))
                        overlap_text = []
                        overlap_len = 0
                        for c in reversed(current_chunk):
                            if overlap_len + len(c) < overlap:
                                overlap_text.insert(0, c)
                                overlap_len += len(c)
                            else:
                                break
                        current_chunk = overlap_text
                        current_length = overlap_len
                    current_chunk.append(sent)
                    current_length += len(sent)
            else:
                if current_length + len(para) > chunk_size and current_chunk:
                    chunks.append(" ".join(current_chunk))
                    overlap_text = []
                    overlap_len = 0
                    for c in reversed(current_chunk):
                        if overlap_len + len(c) < overlap:
                            overlap_text.insert(0, c)
                            overlap_len += len(c)
                        else:
                            break
                    current_chunk = overlap_text
                    current_length = overlap_len
                current_chunk.append(para)
                current_length += len(para)
                
        if current_chunk:
            chunks.append(" ".join(current_chunk))
            
        return [c.strip() for c in chunks if c.strip()]

    def ingest_text(self, text: str, name: str, source_type: str = "file", doc_id: str = None) -> str:
        """Chunks, embeds, and saves a text document to databank.json."""
        if not doc_id:
            import uuid
            doc_id = str(uuid.uuid4())
            
        chunks = self.chunk_text(text)
        if not chunks:
            return doc_id
            
        model = get_embedding_model()
        vectors = model.encode(chunks)
        
        data = self._load_data(self.db_path)
        
        data["documents"].append({
            "id": doc_id,
            "name": name,
            "source_type": source_type,
            "size": len(text),
            "timestamp": time.time()
        })
        
        for idx, (chunk_text, vector) in enumerate(zip(chunks, vectors)):
            data["chunks"].append({
                "doc_id": doc_id,
                "chunk_index": idx,
                "text": chunk_text,
                "vector": vector.tolist()
            })
            
        self._save_data(self.db_path, data)
        print(f"[Data Bank] Ingested document '{name}' ({len(chunks)} chunks) into databank.")
        return doc_id

    def ingest_file(self, file_path: str, original_filename: str) -> str:
        ext = os.path.splitext(original_filename)[1].lower()

        if ext in ('.txt', '.md', '.py', '.json', '.csv', '.js', '.ts', '.css', '.yaml', '.yml'):
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            return self.ingest_text(text, original_filename, "file")

        if ext in ('.html', '.htm'):
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                html = f.read()
            clean_text = self.clean_html(html)
            return self.ingest_text(clean_text, original_filename, "file")

        if ext == '.pdf':
            clean_text = ""
            try:
                clean_text = self.extract_pdf_text(file_path)
            except Exception:
                clean_text = ""
            if len(clean_text.strip()) < 80:
                try:
                    from sanctuary.core import v1_client

                    ocr_md = v1_client.convert_document(file_path, original_filename)
                    if ocr_md:
                        clean_text = ocr_md
                except Exception:
                    pass
            return self.ingest_text(clean_text, original_filename, "file")

        if ext in ('.docx', '.pptx', '.xlsx', '.png', '.jpg', '.jpeg', '.webp', '.tiff'):
            from sanctuary.core import v1_client

            converted = v1_client.convert_document(file_path, original_filename)
            if not converted:
                raise ValueError(
                    f"Converting '{ext}' files requires a Cloud API Key (Docling `/v1/tools/documents/convert/file`)."
                )
            return self.ingest_text(converted, original_filename, "file")

        raise ValueError(f"Unsupported file format: {ext}")

    def ingest_url(self, url: str) -> str:
        clean_text = self.scrape_url(url)
        scraped_title = getattr(self, "_last_scraped_title", "").strip()
        name = scraped_title if scraped_title else url.split("://")[-1].strip("/")
        if len(name) > 60:
            name = name[:57] + "..."
        return self.ingest_text(clean_text, name, "url")

    def list_documents(self) -> list:
        """Lists all uploaded documents and scraped URLs registered in databank.json."""
        data = self._load_data(self.db_path)
        
        chunk_counts = {}
        for chunk in data.get("chunks", []):
            doc_id = chunk["doc_id"]
            chunk_counts[doc_id] = chunk_counts.get(doc_id, 0) + 1
            
        results = []
        for doc in data.get("documents", []):
            if doc.get("source_type") not in ("file", "url"):
                continue
            doc_copy = doc.copy()
            doc_copy["chunk_count"] = chunk_counts.get(doc["id"], 0)
            results.append(doc_copy)
                
        results.sort(key=lambda x: x["timestamp"], reverse=True)
        return results

    def delete_document(self, doc_id: str) -> bool:
        """Removes a document and all its chunks from databank.json."""
        data = self._load_data(self.db_path)
        original_doc_count = len(data["documents"])
        
        data["documents"] = [d for d in data["documents"] if d["id"] != doc_id]
        data["chunks"] = [c for c in data["chunks"] if c["doc_id"] != doc_id]
        
        self._save_data(self.db_path, data)
        return len(data["documents"]) < original_doc_count

    def purge_all(self):
        """Purges databank.json."""
        self._save_data(self.db_path, {"documents": [], "chunks": []})
        print("[Data Bank] Purged all documents and vectors from databank.")

    def query(self, query_text: str, top_k: int = 5, score_threshold: float = 0.25, exclude_source_type: str = None, token_budget: int = None, query_vector=None) -> str:
        """Queries databank.json vector index and returns contextual matching chunks."""
        data = self._load_data(self.db_path)
        
        if not data["chunks"]:
            return ""
            
        docs_map = {d["id"]: d for d in data["documents"]}
        
        filtered_chunks = []
        for chunk in data["chunks"]:
            doc = docs_map.get(chunk["doc_id"])
            if not doc:
                continue
            if exclude_source_type and doc["source_type"] == exclude_source_type:
                continue
            filtered_chunks.append((doc["name"], chunk["text"], chunk["vector"]))
            
        if not filtered_chunks:
            return ""
            
        if query_vector is None:
            model = get_embedding_model()
            query_vector = model.encode(query_text)
        
        query_norm = np.linalg.norm(query_vector)
        if query_norm == 0:
            return ""
            
        results = []
        for doc_name, chunk_text, vector in filtered_chunks:
            chunk_vector = np.array(vector)
            chunk_norm = np.linalg.norm(chunk_vector)
            if chunk_norm == 0:
                continue
                
            similarity = np.dot(query_vector, chunk_vector) / (query_norm * chunk_norm)
            
            if similarity >= score_threshold:
                results.append((similarity, doc_name, chunk_text))
                
        results.sort(key=lambda x: x[0], reverse=True)
        top_results = results[:top_k]

        if len(results) > 1 and (results[0][0] - results[1][0]) < 0.08:
            try:
                from sanctuary.core import v1_client

                if v1_client.is_v1_enabled(require_coop_extensions=True):
                    candidates = results[: max(top_k, min(12, len(results)))]
                    reranked = v1_client.rerank(
                        query_text,
                        [item[2] for item in candidates],
                        top_n=top_k,
                    )
                    if reranked:
                        top_results = [
                            (r_score, candidates[idx][1], candidates[idx][2])
                            for idx, r_score in reranked
                        ]
            except Exception:
                pass

        if not top_results:
            return ""
        
        if token_budget:
            budget_chars = token_budget * 4
            budgeted = []
            char_count = 0
            for result in top_results:
                result_chars = len(result[2])
                if char_count + result_chars > budget_chars and budgeted:
                    break
                budgeted.append(result)
                char_count += result_chars
            top_results = budgeted
        
        best_score = top_results[0][0] if top_results else 0
        best_source = top_results[0][1] if top_results else "none"
        print(f"[RAG] knowledge: {len(top_results)} chunks retrieved (best: {best_score:.3f} from '{best_source}')", flush=True)
            
        formatted_context = []
        for idx, (score, doc_name, text) in enumerate(top_results):
            formatted_context.append(f"[{idx+1}] Source: {doc_name} (Similarity: {score:.2f})\n{text.strip()}")
        return "\n\n".join(formatted_context)

    def query_text(self, query_text: str, top_k: int = 5, score_threshold: float = 0.25) -> list[dict]:
        """Queries databank vector index and returns a list of result dicts containing 'text' and 'score'."""
        data = self._load_data(self.db_path)
        if not data.get("chunks"):
            return []

        model = get_embedding_model()
        query_vector = model.encode(query_text)
        query_norm = np.linalg.norm(query_vector)
        if query_norm == 0:
            return []

        results = []
        for chunk in data.get("chunks", []):
            chunk_vector = np.array(chunk["vector"])
            chunk_norm = np.linalg.norm(chunk_vector)
            if chunk_norm == 0:
                continue

            similarity = float(np.dot(query_vector, chunk_vector) / (query_norm * chunk_norm))
            if similarity >= score_threshold:
                results.append({"text": chunk["text"], "score": similarity})

        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]