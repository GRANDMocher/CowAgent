"""
Memory manager for AgentMesh

Provides high-level interface for memory operations
"""

import time
from typing import List, Optional, Dict, Any
import hashlib

from agent.memory.config import MemoryConfig, get_default_memory_config
from agent.memory.storage import MemoryStorage, MemoryChunk, SearchResult
from agent.memory.chunker import TextChunker
from agent.memory.embedding import EmbeddingProvider, EmbeddingCache
from agent.memory.reranker import Reranker
from agent.memory.summarizer import MemoryFlushManager

_RRF_K = 60


class MemoryManager:
    """
    Memory manager with hybrid search capabilities

    Provides long-term memory for agents with vector and keyword search
    """

    def __init__(
        self,
        config: Optional[MemoryConfig] = None,
        embedding_provider: Optional[EmbeddingProvider] = None,
        llm_model: Optional[Any] = None,
        reranker: Optional[Reranker] = None,
        knowledge_only: bool = False,
    ):
        """
        Initialize memory manager

        Args:
            config: Memory configuration (uses global config if not provided)
            embedding_provider: Custom embedding provider (optional)
            llm_model: LLM model for summarization (optional)
            reranker: Reranker that reorders search candidates (optional)
        """
        self.config = config or get_default_memory_config()

        # Initialize storage
        self.knowledge_only = knowledge_only
        self._knowledge = None
        if knowledge_only:
            # A knowledge search must never open an index in the speaking Agent's workspace.
            from agent.tools.utils.memory_guard import protected_memory
            from common.state_dir import knowledge_dir, knowledge_index_db

            # Check the resolved directory before SQLite can create any files there.
            if protected_memory(knowledge_dir()):
                raise PermissionError("Unsafe knowledge root")
            db_path = knowledge_index_db()
        else:
            from agent.memory.catalog import transaction

            with transaction() as db:
                db.execute("SELECT 1 FROM memory_projects LIMIT 1")
            db_path = self.config.get_db_path()
        self.storage = MemoryStorage(db_path, snippet_max_chars=self.config.snippet_max_chars)

        # Initialize chunker
        self.chunker = TextChunker(
            max_tokens=self.config.chunk_max_tokens, overlap_tokens=self.config.chunk_overlap_tokens
        )

        # Embedding provider is owned by the caller (agent_initializer is the
        # canonical entry point and handles legacy/explicit + state validation).
        # When None is passed, memory degrades to keyword-only search instead
        # of silently re-initializing a vendor here, which would bypass the
        # caller's state checks and risk corrupting the index.
        self.embedding_provider = embedding_provider
        if self.embedding_provider is None:
            from common.log import logger

            logger.info("[MemoryManager] No embedding provider; memory will use keyword search only")

        # Cache for query embeddings (avoids redundant API calls within a session)
        self._embedding_cache = EmbeddingCache()

        # Optional reranker; None means un-reranked retrieval
        self.reranker = reranker

        # Initialize memory flush manager
        workspace_dir = self.config.get_workspace()
        self.flush_manager = MemoryFlushManager(workspace_dir=workspace_dir, llm_model=llm_model)

        self._dirty = True

    async def search(
        self,
        query,
        user_id=None,
        max_results=None,
        min_score=None,
        include_shared=True,
        date_from=None,
        date_to=None,
        project_id=None,
        agent_uid=None,
        memory_type=None,
        cross_project=False,
        include_archived=False,
        knowledge=True,
    ):
        """Use file IDs as scopes in both SQL and vector queries, before ranking."""
        from agent.memory.service import MemoryService, current_memory
        from config import conf

        limit = max(1, min(100, int(max_results or self.config.max_results)))
        threshold = self.config.min_score if min_score is None else float(min_score)
        hits = []
        ctx = current_memory.get()
        if ctx and not self.knowledge_only:
            if user_id and user_id != ctx.user_id:
                raise PermissionError("Invalid user")
            service = MemoryService(ctx)
            cross = cross_project or (project_id and project_id != ctx.project_id)
            methods = cross and not (project_id and memory_type == "detail")
            if cross_project and not project_id and memory_type == "detail":
                raise PermissionError("Details require an explicit project_id")
            filters = dict(
                project_id=project_id,
                all_projects=cross_project and not project_id,
                include_archived=include_archived,
                agent_uid=agent_uid,
                date_from=date_from,
                date_to=date_to,
                memory_type="long_term" if methods else memory_type,
            )
            files = service.files(**filters)
            ids = {f["file_id"] for f in files}
            if ids:
                self.sync_files(file_ids=ids)
                allowed = {f["file_id"]: f for f in service.files(**filters) if f["file_id"] in ids}
                scopes = [("method:" if methods else "") + fid for fid in allowed]
                hits = self._search(query, scopes, limit, threshold)
                visible = {f["file_id"]: f for f in service.files(**filters)}
                hits = [h for h in hits if h.path in visible]
                for hit in hits:
                    hit.provenance = visible[hit.path]
        if (
            knowledge
            and include_shared
            and conf().get("knowledge", True)
            and not any((project_id, agent_uid, memory_type, cross_project, include_archived, date_from, date_to))
        ):
            if self._knowledge is None:
                self._knowledge = MemoryManager(
                    self.config, self.embedding_provider, reranker=self.reranker, knowledge_only=True
                )
            self._knowledge.sync_files()
            hits.extend(self._knowledge._search(query, ["knowledge"], limit, threshold))
        return sorted(hits, key=lambda h: h.score, reverse=True)[:limit]

    def _search(self, query, scopes, limit, threshold):
        from common.log import logger

        if not scopes:
            return []
        vector = []
        if self.embedding_provider:
            try:
                provider = type(self.embedding_provider).__name__
                model = getattr(self.embedding_provider, "model", "")
                embedding = self._embedding_cache.get(query, provider, model)
                if embedding is None:
                    embedding = self.embedding_provider.embed_query(query)
                    self._embedding_cache.put(query, provider, model, embedding)
                vector = self.storage.search_vector(embedding, scopes=scopes, limit=limit * 2)
            except Exception:
                logger.warning("[Memory] Vector search failed, using keywords")
        words = self.storage.search_keyword(query, scopes=scopes, limit=limit * 2)
        merged = self._merge_results(vector, words, self.config.vector_weight, self.config.keyword_weight)
        top = self._apply_hit_boost(self._rerank(query, [h for h in merged if h.score >= threshold]))[:limit]
        if top and self._hit_boost_enabled():
            try:
                self.storage.record_hits([self._fusion_key(r) for r in top])
            except Exception:
                logger.warning("[Memory] Hit recording unavailable")
        return top

    async def sync(self, force=False):
        self.sync_files(force=force)

    def sync_files(self, force=False, file_ids=None):
        """Project rebuilds replace derived tables only. Knowledge has its own shared index."""
        from agent.memory.service import catalog_path, digest, facts
        from agent.memory.catalog import transaction
        from common.state_dir import knowledge_dir
        from common.log import logger

        targets = []
        if self.knowledge_only:
            from agent.tools.utils.memory_guard import protected_memory

            root = knowledge_dir().resolve()
            if protected_memory(root):
                raise PermissionError("Unsafe knowledge root")
            if not root.is_dir():
                return
            for path in root.rglob("*.[mM][dD]"):
                if path.resolve() != path or protected_memory(path) or path in (root / "index.md", root / "log.md"):
                    continue
                targets.append((path, "knowledge/" + path.relative_to(root).as_posix(), "knowledge"))
            for stale in set(self.storage.list_paths("knowledge")) - {key for _, key, _ in targets}:
                self.storage.delete_by_path(stale)
        else:
            with transaction() as db:
                rows = db.execute("SELECT * FROM memory_files").fetchall()
                for row in rows:
                    key = row["file_id"]
                    if file_ids is not None and key not in file_ids:
                        continue
                    path = catalog_path(db, row)
                    if not path.exists() and not row["content_hash"]:
                        continue
                    targets.append((path, key, row["memory_type"]))
            if file_ids is None and not force:
                for stale in set(self.storage.list_paths("memory")) - {row["file_id"] for row in rows}:
                    self.storage.delete_by_path(stale)

        prepared = []
        chunks = []
        indexed = []
        for path, key, kind in targets:
            text = path.read_text(encoding="utf8")
            source = "knowledge" if self.knowledge_only else "memory"
            fingerprint = digest(text)
            storage_hash = ("knowledge:" if self.knowledge_only else "") + fingerprint
            if not self.knowledge_only:
                indexed.append((fingerprint, key))
            # A keyword-only index is usable immediately and remains eligible
            # for vector backfill when the configured provider comes back.
            if not force:
                stored = self.storage.get_file_hash(key)
                if stored == storage_hash or (not self.embedding_provider and stored == "text:" + storage_hash):
                    continue
            # A separate projection prevents cross-project snippets from including
            # neighboring decisions or milestones, even in the same Markdown chunk.
            projections = [("knowledge" if self.knowledge_only else key, text)]
            if kind == "long_term":
                projections.append(("method:" + key, facts(text, True, True)))
            batch = []
            for scope, body in projections:
                for part in self.chunker.chunk_markdown(body):
                    batch.append(
                        MemoryChunk(
                            self._generate_chunk_id(scope + key, part.start_line, part.end_line, part.part),
                            None,
                            scope,
                            source,
                            key,
                            part.start_line,
                            part.end_line,
                            part.text,
                            None,
                            digest(part.text),
                        )
                    )
            stat = path.stat()
            prepared.append((key, source, storage_hash, stat, batch))
            chunks.extend(batch)
        if self.embedding_provider and chunks:
            try:
                vectors = self.embedding_provider.embed_batch([c.text for c in chunks])
                if len(vectors) != len(chunks) or not all(vectors):
                    raise ValueError("Missing embeddings")
                for chunk, vector in zip(chunks, vectors):
                    chunk.embedding = vector
            except Exception:
                if force:
                    raise
                logger.warning("[Memory] Embedding failed, refreshing keywords and retrying vectors later")
                for chunk in chunks:
                    chunk.embedding = None
        if not self.embedding_provider or (chunks and chunks[0].embedding is None):
            prepared = [(key, src, "text:" + h, stat, batch) for key, src, h, stat, batch in prepared]
        removed = 0
        if force and not self.knowledge_only and file_ids is None:
            files = [(key, src, h, int(stat.st_mtime), stat.st_size) for key, src, h, stat, _ in prepared]
            removed = self.storage.replace_index(chunks, files, TextChunker.CHUNKER_VERSION)
        else:
            for entry in prepared:
                self.storage.replace_file(*entry)
        if indexed:
            with transaction() as db:
                for fingerprint, key in indexed:
                    row = db.execute("SELECT * FROM memory_files WHERE file_id=?", (key,)).fetchone()
                    if row and digest(catalog_path(db, row).read_text(encoding="utf8")) == fingerprint:
                        db.execute(
                            "UPDATE memory_files SET content_hash=?,index_status='ready' WHERE file_id=?",
                            (fingerprint, key),
                        )
        self._dirty = False
        return removed

    def flush_memory(
        self,
        messages: list,
        user_id: Optional[str] = None,
        reason: str = "threshold",
        max_messages: int = 10,
        context_summary_callback=None,
    ) -> bool:
        """
        Flush conversation summary to daily memory file.

        Args:
            messages: Conversation message list
            user_id: Optional user ID
            reason: "threshold" | "overflow" | "daily_summary"
            max_messages: Max recent messages to include (0 = all)
            context_summary_callback: Optional callback(str) invoked with the
                daily summary text for in-context injection

        Returns:
            True if flush was dispatched
        """
        success = self.flush_manager.flush_from_messages(
            messages=messages,
            user_id=user_id,
            reason=reason,
            max_messages=max_messages,
            context_summary_callback=context_summary_callback,
        )
        if success:
            self._dirty = True
        return success

    def visible_stats(self):
        """Scope status counts before aggregation, including on the command channel."""
        from agent.memory.service import MemoryService

        ids = [item["file_id"] for item in MemoryService().files()]
        chunks = embedded = 0
        for start in range(0, len(ids), 500):
            batch = ids[start : start + 500]
            clause = ",".join("?" for _ in batch)
            counts = self.storage.conn.execute(
                f"SELECT count(*),count(embedding) FROM chunks WHERE scope IN ({clause})", batch
            ).fetchone()
            chunks += counts[0]
            embedded += counts[1]
        return {"files": len(ids), "chunks": chunks, "embedded": embedded}

    def get_status(self) -> Dict[str, Any]:
        """Get memory status"""
        stats = self.visible_stats()
        return {
            "chunks": stats["chunks"],
            "files": stats["files"],
            "workspace": str(self.config.get_workspace()),
            "dirty": self._dirty,
            "embedding_enabled": self.embedding_provider is not None,
            "embedding_provider": self.config.embedding_provider if self.embedding_provider else "disabled",
            "embedding_model": self.config.embedding_model if self.embedding_provider else "N/A",
            "search_mode": "hybrid (vector + keyword)" if self.embedding_provider else "keyword only (FTS5)",
            "rerank_enabled": self.reranker is not None,
        }

    def mark_dirty(self):
        """Mark memory as dirty (needs sync)"""
        self._dirty = True

    def close(self):
        """Close memory manager and release resources"""
        self.storage.close()
        if self._knowledge:
            self._knowledge.close()

    # Helper methods

    def _generate_chunk_id(self, path: str, start_line: int, end_line: int, part: int = 0) -> str:
        """Generate unique chunk ID; `part` separates the pieces of one split line."""
        content = f"{path}:{start_line}:{end_line}"
        if part:
            content += f":{part}"
        return hashlib.md5(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _normalize_weights(vector_weight: float, keyword_weight: float) -> tuple:
        """Clamp fusion weights into a valid (non-negative, finite) pair.

        The fused score is rescaled by the weight sum, so only the *ratio*
        between the two weights matters. Negative and non-finite weights (NaN,
        +/-inf) are clamped to 0, and an all-zero pair falls back to equal
        weighting, so a misconfigured value can never produce a negative or
        meaningless combined score.
        """
        import math

        try:
            v = float(vector_weight)
            k = float(keyword_weight)
        except (TypeError, ValueError):
            return 0.5, 0.5
        v = v if (math.isfinite(v) and v > 0) else 0.0
        k = k if (math.isfinite(k) and k > 0) else 0.0
        if v == 0.0 and k == 0.0:
            return 0.5, 0.5
        return v, k

    @staticmethod
    def _fusion_key(result: "SearchResult") -> tuple:
        """Per-chunk identity for fusion and hit bookkeeping.

        Hard-split pieces of one long line share (path, start_line,
        end_line); keying on the triple collapsed them into one fusion
        entry, let the worst piece's rank overwrite the best one's, and
        credited sibling pieces for hits they never matched. The chunk id
        separates them; results without one (hand-built doubles) keep the
        legacy triple key.
        """
        # Always a 4-tuple so storage-side bookkeeping can unpack uniformly;
        # a missing id leaves the first slot None and the positional triple
        # still distinguishes the result.
        return (
            getattr(result, "chunk_id", None),
            result.path,
            result.start_line,
            result.end_line,
        )

    @staticmethod
    def _rrf_scores(results: List[SearchResult], weight: float) -> Dict[tuple, float]:
        """Weighted reciprocal-rank contribution of one channel's sorted results.

        ``search_vector`` and ``search_keyword`` both return their results in
        descending relevance order, so the position index is the rank. Only the
        rank is used, so raw cosine similarity and the BM25-derived keyword
        score, which live on incommensurable scales, never have to be compared.
        A chunk keeps its best rank if a channel returns it more than once.
        """
        scores: Dict[tuple, float] = {}
        for rank, r in enumerate(results):
            key = MemoryManager._fusion_key(r)
            if key not in scores:
                scores[key] = weight / (_RRF_K + rank + 1)
        return scores

    def _merge_results(
        self,
        vector_results: List[SearchResult],
        keyword_results: List[SearchResult],
        vector_weight: float,
        keyword_weight: float,
    ) -> List[SearchResult]:
        """Merge vector and keyword search results with temporal decay.

        Weighted reciprocal-rank fusion: each channel adds weight / (k + rank)
        and the sum is scaled so a chunk ranked first by every channel that
        returned results scores 1.0 (keyword-only mode included). A chunk both
        channels agree on outranks one that only a single channel ranks highly.
        """
        vector_weight, keyword_weight = self._normalize_weights(vector_weight, keyword_weight)
        vector_rrf = self._rrf_scores(vector_results, vector_weight)
        keyword_rrf = self._rrf_scores(keyword_results, keyword_weight)
        best = ((vector_weight if vector_rrf else 0.0) + (keyword_weight if keyword_rrf else 0.0)) / (_RRF_K + 1)
        if best <= 0:
            return []

        # Keep the first (vector-first) result per chunk for reconstruction;
        # either channel carries the same snippet/source/path metadata.
        result_map: Dict[tuple, SearchResult] = {}
        for result in vector_results + keyword_results:
            result_map.setdefault(MemoryManager._fusion_key(result), result)

        merged_results = []
        for key in set(vector_rrf) | set(keyword_rrf):
            result = result_map[key]
            combined_score = (vector_rrf.get(key, 0.0) + keyword_rrf.get(key, 0.0)) / best

            merged_results.append(
                SearchResult(
                    path=result.path,
                    start_line=result.start_line,
                    end_line=result.end_line,
                    score=combined_score,
                    snippet=result.snippet,
                    source=result.source,
                    user_id=result.user_id,
                    chunk_id=getattr(result, "chunk_id", None),
                )
            )

        merged_results.sort(key=lambda r: r.score, reverse=True)
        return merged_results

    def _rerank(self, query: str, results: List[SearchResult]) -> List[SearchResult]:
        """Reorder candidates by the reranker's relevance scores.

        Replaces each candidate's fused score with the reranker's score (still
        subject to temporal decay), then re-sorts. Returns ``results``
        unchanged when no reranker is configured, and falls back to them when
        rerank fails, the same way vector search degrades to keyword-only.
        """
        if self.reranker is None or not results:
            return results

        from common.log import logger

        try:
            scores = self.reranker.rerank(query, [r.snippet for r in results])
            if len(scores) != len(results):
                raise ValueError(f"expected {len(results)} scores, got {len(scores)}")
        except Exception as e:
            logger.warning(f"[MemoryManager] Rerank failed, keeping fused order: {e}")
            return results

        reranked = []
        for result, score in zip(results, scores):
            decayed = score
            reranked.append(
                SearchResult(
                    path=result.path,
                    start_line=result.start_line,
                    end_line=result.end_line,
                    score=decayed,
                    snippet=result.snippet,
                    source=result.source,
                    user_id=result.user_id,
                    chunk_id=getattr(result, "chunk_id", None),
                )
            )

        reranked.sort(key=lambda r: r.score, reverse=True)
        return reranked

    def _hit_boost_params(self):
        """(weight, cap) of the hit-popularity boost; weight 0 means off."""
        config = getattr(self, "config", None)
        weight = float(getattr(config, "hit_boost_weight", 0.0) or 0.0)
        cap = float(getattr(config, "hit_boost_max", 1.25) or 1.25)
        return weight, cap

    def _hit_boost_enabled(self) -> bool:
        """Opt-in: a retrieval hit is not proof of usefulness, so by default
        both the re-ranking and the per-search hit write-back stay off."""
        weight, cap = self._hit_boost_params()
        return weight > 0 and cap > 1.0

    def _apply_hit_boost(self, results: List[SearchResult]) -> List[SearchResult]:
        """Nudge chunks that were retrieved often (and recently) up the ranking.

        The multiplier is ``1 + w*log2(1 + hits)`` plus a same-sized recency
        term that decays over a week since ``last_hit_at``, capped at
        ``hit_boost_max``. The log keeps the curve flat at the high end and the
        cap bounds the feedback loop, so repeated queries can only re-order
        near-equal candidates, never crowd out everything else. The boost is
        opt-in: with the default ``hit_boost_weight = 0`` this returns the
        results untouched and ``search()`` skips the hit write-back too.

        Uses getattr lookups so a bare instance (tests call the pure fusion
        helpers without storage/config) degrades to a no-op, and any storage
        failure degrades to the unboosted order like rerank does.
        """
        if not results:
            return results
        storage = getattr(self, "storage", None)
        if storage is None or not hasattr(storage, "get_hit_stats"):
            return results
        if not self._hit_boost_enabled():
            return results

        weight, cap = self._hit_boost_params()

        import math

        from common.log import logger

        try:
            keys = [MemoryManager._fusion_key(r) for r in results]
            stats = storage.get_hit_stats(keys)
        except Exception as e:
            logger.warning(f"[MemoryManager] Hit stats unavailable, skipping boost: {e}")
            return results

        now = time.time()
        boosted = []
        for result in results:
            hits, last_hit_at = stats.get(MemoryManager._fusion_key(result), (0, None))
            factor = 1.0 + weight * math.log2(1.0 + max(0, int(hits or 0)))
            if last_hit_at:
                age_days = max(0.0, (now - float(last_hit_at)) / 86400.0)
                factor += weight * math.exp(-age_days / 7.0)
            boosted.append(
                SearchResult(
                    path=result.path,
                    start_line=result.start_line,
                    end_line=result.end_line,
                    score=result.score * min(factor, cap),
                    chunk_id=getattr(result, "chunk_id", None),
                    snippet=result.snippet,
                    source=result.source,
                    user_id=result.user_id,
                )
            )

        boosted.sort(key=lambda r: r.score, reverse=True)
        return boosted
