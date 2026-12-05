"""Drain-inspired fixed-depth prefix tree log template clustering."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Iterable


_MASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
        ),
        "<UUID>",
    ),
    (
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
        ),
        "<TIME>",
    ),
    (
        re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"),
        "<IP>",
    ),
    (
        re.compile(r"\b0x[0-9a-fA-F]+\b"),
        "<HEX>",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?![A-Za-z0-9_])"),
        "<NUM>",
    ),
)

_WILDCARDS = frozenset({"<*>", "<UUID>", "<TIME>", "<IP>", "<HEX>", "<NUM>"})


def mask_message(text: str, extra_delimiters: tuple[str, ...] = ()) -> list[str]:
    """Normalize variable tokens in a log line and split into clean tokens."""
    normalized = text.strip()
    for delim in extra_delimiters:
        if delim:
            normalized = normalized.replace(delim, " ")
    for pattern, placeholder in _MASK_PATTERNS:
        normalized = pattern.sub(placeholder, normalized)
    return [tok for tok in normalized.split() if tok]


@dataclass(slots=True)
class LogCluster:
    """Represents a discovered log template cluster."""

    cluster_id: int
    tokens: list[str]
    count: int = 1
    sample_raw: str = ""

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


@dataclass(slots=True)
class _PrefixNode:
    children: dict[str, _PrefixNode] = field(default_factory=dict)
    clusters: list[LogCluster] = field(default_factory=list)


class DrainMiner:
    """Fixed-depth prefix tree log template miner."""

    def __init__(
        self,
        *,
        depth: int = 4,
        sim_threshold: float = 0.4,
        max_children: int = 100,
        extra_delimiters: tuple[str, ...] = (),
    ) -> None:
        if depth < 2:
            raise ValueError("depth must be at least 2")
        if not 0.0 < sim_threshold <= 1.0:
            raise ValueError("sim_threshold must be in (0, 1]")
        self.depth = depth
        self.max_node_depth = max(1, depth - 2)
        self.sim_threshold = sim_threshold
        self.max_children = max_children
        self.extra_delimiters = extra_delimiters

        self._length_roots: dict[int, _PrefixNode] = {}
        self._clusters: list[LogCluster] = []
        self._cluster_nodes: dict[int, _PrefixNode] = {}
        self._total: int = 0

    @property
    def total_messages(self) -> int:
        return self._total

    def add_message(self, message: str) -> LogCluster:
        """Ingest one log message and return its matched or created cluster."""
        tokens = mask_message(message, self.extra_delimiters)
        if not tokens:
            tokens = ["<EMPTY>"]
        self._total += 1

        seq_len = len(tokens)
        len_node = self._length_roots.get(seq_len)
        if len_node is None:
            len_node = _PrefixNode()
            self._length_roots[seq_len] = len_node

        leaf_node = self._tree_search(len_node, tokens)
        candidates = (
            leaf_node.clusters
            if not leaf_node.children
            else self._collect_clusters(leaf_node)
        )
        matched = self._fast_match(candidates, tokens)

        if matched is not None:
            old_prefix = list(matched.tokens[: self.max_node_depth])
            self._merge_template(matched, tokens)
            matched.count += 1
            if matched.tokens[: self.max_node_depth] != old_prefix:
                self._remove_cluster(len_node, matched)
                self._add_cluster_to_tree(len_node, matched)
            return matched

        cluster = LogCluster(
            cluster_id=len(self._clusters) + 1,
            tokens=list(tokens),
            count=1,
            sample_raw=message,
        )
        self._clusters.append(cluster)
        self._add_cluster_to_tree(len_node, cluster)
        return cluster

    def add_all(self, messages: Iterable[str]) -> list[LogCluster]:
        for msg in messages:
            self.add_message(msg)
        return self.clusters()

    def clusters(self) -> list[LogCluster]:
        """Return clusters ordered by descending frequency."""
        return sorted(self._clusters, key=lambda c: (-c.count, c.cluster_id))

    def _tree_search(self, len_node: _PrefixNode, tokens: list[str]) -> _PrefixNode:
        node = len_node
        depth_limit = min(self.max_node_depth, len(tokens))
        for idx in range(depth_limit):
            if not node.children:
                return node
            tok = tokens[idx]
            if tok in node.children:
                node = node.children[tok]
            elif "<*>" in node.children:
                node = node.children["<*>"]
            else:
                return node
        return node

    def _add_cluster_to_tree(self, len_node: _PrefixNode, cluster: LogCluster) -> None:
        node = len_node
        tokens = cluster.tokens
        depth_limit = min(self.max_node_depth, len(tokens))
        for idx in range(depth_limit):
            tok = tokens[idx]
            key = "<*>" if tok in _WILDCARDS else tok
            if key in node.children:
                node = node.children[key]
            elif "<*>" in node.children and (
                len(node.children) >= self.max_children or key == "<*>"
            ):
                node = node.children["<*>"]
            elif len(node.children) + 1 < self.max_children:
                nxt = _PrefixNode()
                node.children[key] = nxt
                node = nxt
            else:
                nxt = node.children.get("<*>")
                if nxt is None:
                    nxt = _PrefixNode()
                    node.children["<*>"] = nxt
                node = nxt
        node.clusters.append(cluster)
        self._cluster_nodes[cluster.cluster_id] = node

    def _remove_cluster(self, len_node: _PrefixNode, cluster: LogCluster) -> None:
        node = self._cluster_nodes.pop(cluster.cluster_id, None)
        if node is not None and cluster in node.clusters:
            node.clusters.remove(cluster)

    @staticmethod
    def _collect_clusters(root: _PrefixNode, limit: int = 256) -> list[LogCluster]:
        found: list[LogCluster] = []
        stack: list[_PrefixNode] = [root]
        while stack and len(found) < limit:
            node = stack.pop()
            if node.clusters:
                found.extend(node.clusters)
            for child in node.children.values():
                stack.append(child)
        return found

    def _fast_match(
        self,
        candidates: list[LogCluster],
        tokens: list[str],
    ) -> LogCluster | None:
        best_cluster: LogCluster | None = None
        best_sim = -1.0
        best_params = len(tokens) + 1

        for cluster in candidates:
            sim, param_count = self._seq_similarity(cluster.tokens, tokens)
            if sim >= self.sim_threshold:
                if sim > best_sim or (sim == best_sim and param_count < best_params):
                    best_sim = sim
                    best_params = param_count
                    best_cluster = cluster
        return best_cluster

    @staticmethod
    def _seq_similarity(seq_a: list[str], seq_b: list[str]) -> tuple[float, int]:
        if len(seq_a) != len(seq_b):
            return 0.0, len(seq_b)
        matches = 0
        params = 0
        for tok_a, tok_b in zip(seq_a, seq_b):
            if tok_a == "<*>":
                params += 1
            elif tok_a == tok_b:
                matches += 1
                if tok_a in _WILDCARDS:
                    params += 1
        return matches / len(seq_a), params

    @staticmethod
    def _merge_template(cluster: LogCluster, tokens: list[str]) -> None:
        for idx, (tmpl_tok, msg_tok) in enumerate(zip(cluster.tokens, tokens)):
            if tmpl_tok != msg_tok:
                cluster.tokens[idx] = "<*>"
