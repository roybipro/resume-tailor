"""Deterministic lexical relevance of profile content to a JD analysis (BM25 + skill overlap).

Every bullet becomes a document made of its text, its skill tags and its entry's context (job
title / project name and technologies / degree). The query is the JD analysis, weighted:

* must-have requirements x2, nice-to-haves x1, responsibilities and keywords (and the title)
  x0.5 - each requirement contributes each of its terms once;
* a canonical-skill overlap bonus: a skill the JD asks for that the bullet mentions or is
  tagged with (``SkillVocab`` canonical names, so ``Postgres`` == ``PostgreSQL``) adds its JD
  weight; a skill only *implied* by the bullet (``scikit-learn`` implies ``Machine Learning``,
  ``PostgreSQL`` implies ``SQL``) adds half. Implications only affect ranking, never text.

BM25 is implemented here (no dependency). The entry context is a second BM25 field with a
lower weight, so a matching job title lifts all of that job's bullets a little without
outranking bullets that match on their own.

An optional dense re-ranker (``sentence-transformers``, extra ``ml``) can blend semantic
similarity into the score; it is used only when passed in (see :func:`get_dense_reranker`).
Everything else is pure and deterministic: same inputs, same ranking.
"""

import importlib.util
import logging
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

from app.grounding.facts import extract_skills
from app.grounding.skills_vocab import SkillVocab
from app.schemas.jd import JDAnalysis
from app.schemas.profile import (
    BulletEntry,
    BulletSection,
    EducationEntry,
    Entry,
    ExperienceEntry,
    MasterProfile,
    ProjectEntry,
    PublicationEntry,
    SectionName,
    SkillGroup,
)

logger = logging.getLogger(__name__)

WEIGHT_MUST = 2.0
WEIGHT_NICE = 1.0
WEIGHT_RESPONSIBILITY = 0.5
WEIGHT_KEYWORD = 0.5
WEIGHT_TITLE = 0.5

CONTEXT_FIELD_WEIGHT = 0.35
"""BM25 score of the entry context counts this much relative to the bullet's own text."""
SKILL_BONUS = 1.5
"""Multiplier on the JD weight of each canonical skill the bullet mentions."""
IMPLIED_SKILL_FACTOR = 0.5
"""Fraction of the skill bonus for skills that are only implied (see ``IMPLIED_SKILLS``)."""
ENTRY_SECONDARY_WEIGHT = 0.3
"""Entry relevance = best bullet + this x (2nd + 3rd best bullets)."""
DENSE_ALPHA = 0.3
"""Share of the dense similarity in the blended score when a re-ranker is used."""

BM25_K1 = 1.5
BM25_B = 0.75

# Broader skills implied by a more specific one. Used only to score relevance (a JD asking
# for "Machine Learning" should prefer a LightGBM bullet); never used to write or verify text.
_ML = "Machine Learning"
_DL = "Deep Learning"
IMPLIED_SKILLS: dict[str, tuple[str, ...]] = {
    "PyTorch": (_ML, _DL),
    "TensorFlow": (_ML, _DL),
    "Keras": (_ML, _DL),
    "JAX": (_ML, _DL),
    "CUDA": (_DL,),
    "Hugging Face": (_ML, _DL, "NLP"),
    "Sentence Transformers": (_ML, _DL, "NLP"),
    "LLMs": (_ML, _DL, "NLP", "Generative AI"),
    "RAG": (_ML, "NLP", "LLMs", "Generative AI"),
    "LangChain": (_ML, "LLMs"),
    "LlamaIndex": (_ML, "LLMs"),
    "scikit-learn": (_ML,),
    "XGBoost": (_ML,),
    "LightGBM": (_ML,),
    "MLflow": (_ML, "MLOps"),
    "Kubeflow": (_ML, "MLOps"),
    "Amazon SageMaker": (_ML, "MLOps", "AWS"),
    "Vertex AI": (_ML, "MLOps", "GCP"),
    "ONNX": (_ML,),
    "OpenCV": ("Computer Vision",),
    "spaCy": ("NLP",),
    "NLTK": ("NLP",),
    _DL: (_ML,),
    "NLP": (_ML,),
    "Computer Vision": (_ML,),
    "Reinforcement Learning": (_ML,),
    "PostgreSQL": ("SQL",),
    "MySQL": ("SQL",),
    "SQLite": ("SQL",),
    "SQL Server": ("SQL",),
    "Oracle Database": ("SQL",),
    "Snowflake": ("SQL",),
    "BigQuery": ("SQL",),
    "Redshift": ("SQL",),
    "ClickHouse": ("SQL",),
    "PySpark": ("Python", "Apache Spark"),
    "pandas": ("Python",),
    "NumPy": ("Python",),
    "FastAPI": ("Python", "REST APIs"),
    "Django": ("Python",),
    "Flask": ("Python",),
    "pytest": ("Python",),
    "Apache Airflow": ("Python", "ETL"),
    "GitHub Actions": ("CI/CD", "Git"),
    "GitLab CI": ("CI/CD", "Git"),
    "Jenkins": ("CI/CD",),
    "CircleCI": ("CI/CD",),
    "Kubernetes": ("Docker",),
    "Helm": ("Kubernetes",),
    "Amazon S3": ("AWS",),
    "Amazon EC2": ("AWS",),
    "AWS Lambda": ("AWS", "Serverless"),
    "DynamoDB": ("AWS", "NoSQL"),
    "MongoDB": ("NoSQL",),
    "Express": ("Node.js",),
    "NestJS": ("Node.js", "TypeScript"),
    "Next.js": ("React",),
    "React Native": ("React",),
}

# Function words plus JD boilerplate that says nothing about the work itself.
_STOPWORDS_TEXT = """
    a an and are as at be been being but by can could did do does for from had has have how i
    if in into is it its itself me more most my no nor not of off on once only or other our out
    over own same she should so some such than that the their them then there these they this
    those through to too under until up very was we were what when where which while who whom
    why will with would you your yours us across within via per using use used also etc
    experience experienced skill skills strong solid good great excellent ability able proven
    knowledge familiarity familiar understanding working work hands-on hands plus preferred
    required requirement requirements must nice bonus year years degree related field currently
    including include includes new well like least team teams role candidate candidates
"""
STOPWORDS: frozenset[str] = frozenset(_STOPWORDS_TEXT.split())

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#]*(?:[.\-'][a-z0-9+#]+)*")


def _stem(word: str) -> str:
    """Tiny suffix stripper (deterministic, conservative): models->model, trained->train."""
    if len(word) <= 3 or not word.isalpha():
        return word
    if word.endswith("sses"):
        word = word[:-2]
    elif word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if word.endswith("ing") and len(word) > 5:
        word = word[:-3]
    elif word.endswith("ed") and len(word) > 4:
        word = word[:-2]
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]
    if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "lsz":
        word = word[:-1]  # "planned" -> "plann" -> "plan"
    return word


def tokenize(text: str) -> list[str]:
    """Lowercased, stop-word-free, lightly stemmed terms. Pure numbers are dropped."""
    terms: list[str] = []
    for raw in _TOKEN_RE.findall(text.lower()):
        parts = [raw, *raw.split("-")] if "-" in raw else [raw]
        for part in parts:
            part = part.strip("'.")
            if not part or part in STOPWORDS or part.replace(".", "").isdigit():
                continue
            terms.append(_stem(part))
    return terms


class BM25:
    """Okapi BM25 over pre-tokenized documents with a weighted bag-of-terms query."""

    def __init__(
        self, docs: Sequence[Sequence[str]], *, k1: float = BM25_K1, b: float = BM25_B
    ) -> None:
        self.k1 = k1
        self.b = b
        self._tfs = [Counter(doc) for doc in docs]
        self._lengths = [len(doc) for doc in docs]
        self._avgdl = (sum(self._lengths) / len(docs)) if docs else 0.0
        df: Counter[str] = Counter()
        for tf in self._tfs:
            df.update(tf.keys())
        n = len(docs)
        self._idf = {t: math.log(1.0 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def __len__(self) -> int:
        return len(self._tfs)

    def idf(self, term: str) -> float:
        return self._idf.get(term, 0.0)

    def score(self, query: Mapping[str, float], index: int) -> float:
        tf = self._tfs[index]
        if not tf or self._avgdl == 0:
            return 0.0
        norm = self.k1 * (1 - self.b + self.b * self._lengths[index] / self._avgdl)
        total = 0.0
        for term in sorted(query):  # sorted: float sums are order-dependent
            freq = tf.get(term, 0)
            if freq:
                total += query[term] * self._idf[term] * freq * (self.k1 + 1) / (freq + norm)
        return total


@dataclass(frozen=True)
class WeightedText:
    text: str
    weight: float


def jd_query_parts(analysis: JDAnalysis) -> list[WeightedText]:
    """The JD analysis as weighted texts (never the raw JD text)."""
    parts = [WeightedText(r.text, WEIGHT_MUST) for r in analysis.must_haves]
    parts += [WeightedText(r.text, WEIGHT_NICE) for r in analysis.nice_to_haves]
    parts += [WeightedText(t, WEIGHT_RESPONSIBILITY) for t in analysis.responsibilities]
    parts += [WeightedText(k, WEIGHT_KEYWORD) for k in analysis.keywords]
    if analysis.title:
        parts.append(WeightedText(analysis.title, WEIGHT_TITLE))
    return parts


def query_terms(parts: Iterable[WeightedText]) -> dict[str, float]:
    """Term -> summed weight; each part counts each of its terms once."""
    weights: dict[str, float] = {}
    for part in parts:
        for term in sorted(set(tokenize(part.text))):
            weights[term] = weights.get(term, 0.0) + part.weight
    return weights


def jd_skill_weights(analysis: JDAnalysis, vocab: SkillVocab) -> dict[str, float]:
    """Canonical skill -> highest JD weight it appears with."""
    weights: dict[str, float] = {}

    def add(names: Iterable[str], weight: float) -> None:
        for name in names:
            canonical = vocab.canonical(name) or (name if name in vocab else None)
            if canonical is not None and weights.get(canonical, 0.0) < weight:
                weights[canonical] = weight

    for priority, req in analysis.requirements():
        weight = WEIGHT_MUST if priority == "must" else WEIGHT_NICE
        add(req.skills, weight)
        add(extract_skills(req.text, vocab), weight)
    add(analysis.keywords, WEIGHT_KEYWORD)
    for text in [*analysis.responsibilities, analysis.title]:
        add(extract_skills(text, vocab), WEIGHT_RESPONSIBILITY)
    return weights


def canonical_skills(names: Iterable[str], text: str, vocab: SkillVocab) -> list[str]:
    """Canonical names of tagged ``names`` plus skills found in ``text`` (deduped, ordered)."""
    out: list[str] = []
    for name in names:
        canonical = vocab.canonical(name)
        if canonical is not None and canonical not in out:
            out.append(canonical)
    for skill in extract_skills(text, vocab):
        if skill not in out:
            out.append(skill)
    return out


def implied_skills(direct: Iterable[str]) -> list[str]:
    """Skills implied (transitively) by ``direct`` that are not in ``direct`` themselves."""
    have = list(direct)
    out: list[str] = []
    frontier = list(have)
    while frontier:
        skill = frontier.pop(0)
        for implied in IMPLIED_SKILLS.get(skill, ()):
            if implied not in have and implied not in out:
                out.append(implied)
                frontier.append(implied)
    return out


def skill_bonus(direct: Sequence[str], jd_skills: Mapping[str, float]) -> tuple[float, list[str]]:
    """Bonus for JD skills the content mentions (full) or implies (partial); matched names."""
    matched = [s for s in direct if s in jd_skills]
    bonus = sum(jd_skills[s] for s in matched)
    implied = [s for s in implied_skills(direct) if s in jd_skills and s not in matched]
    bonus += IMPLIED_SKILL_FACTOR * sum(jd_skills[s] for s in implied)
    return SKILL_BONUS * bonus, matched


def entry_context(entry: Entry) -> str:
    """Text describing an entry (not its bullets) used as the bullets' context field."""
    if isinstance(entry, ExperienceEntry):
        return entry.title
    if isinstance(entry, ProjectEntry):
        return " ".join([entry.name, entry.role or "", *entry.technologies])
    if isinstance(entry, EducationEntry):
        return " ".join([entry.degree or "", entry.field or ""])
    if isinstance(entry, PublicationEntry):
        return " ".join([entry.title, entry.venue or ""])
    return " ".join([entry.category, *entry.items])


def _entry_tags(entry: Entry) -> list[str]:
    if isinstance(entry, ProjectEntry):
        return list(entry.technologies)
    if isinstance(entry, SkillGroup):
        return list(entry.items)
    return []


class DenseReranker(Protocol):
    """Semantic similarity of each doc to the query, each in [0, 1] (higher = closer)."""

    def similarities(self, query: str, docs: Sequence[str]) -> list[float]: ...


@dataclass(frozen=True)
class BulletScore:
    bullet_id: str
    entry_id: str
    section: SectionName
    order: int
    """Position in profile document order (stable tie-break)."""
    score: float
    lexical: float
    skill_bonus: float
    matched_skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class Ranking:
    bullets: dict[str, BulletScore]
    entries: dict[str, float]
    """Entry ID -> relevance (every entry of every section, skill groups included)."""
    jd_skills: dict[str, float] = field(default_factory=dict)

    def ranked_bullets(self) -> list[BulletScore]:
        return sorted(self.bullets.values(), key=lambda s: (-s.score, s.order))

    def relevance(self) -> dict[str, float]:
        """Bullet and entry IDs -> relevance, for the page budget."""
        out = dict(self.entries)
        out.update({bid: s.score for bid, s in self.bullets.items()})
        return out


def _round(value: float) -> float:
    return round(value, 9)  # keep tiny float noise out of comparisons and JSON


def rank_profile(
    profile: MasterProfile,
    analysis: JDAnalysis,
    *,
    vocab: SkillVocab | None = None,
    reranker: DenseReranker | None = None,
) -> Ranking:
    """Score every bullet (and entry) of ``profile`` against ``analysis``."""
    vocab = vocab or SkillVocab.from_profile(profile)
    parts = jd_query_parts(analysis)
    query = query_terms(parts)
    jd_skills = jd_skill_weights(analysis, vocab)

    bullet_rows: list[tuple[BulletSection, BulletEntry, str, list[str], list[str]]] = []
    for bullet_section, bullet_entry, bullet in profile.iter_bullets():
        if not bullet.id or not bullet_entry.id:
            continue
        skills = canonical_skills(bullet.skills, bullet.text, vocab)
        terms = tokenize(" ".join([bullet.text, *bullet.skills]))
        bullet_rows.append((bullet_section, bullet_entry, bullet.id, skills, terms))

    entries = [(s, e) for s, e in profile.iter_entries() if e.id]
    contexts = BM25([tokenize(entry_context(e)) for _, e in entries])
    context_index = {e.id: i for i, (_, e) in enumerate(entries)}
    texts = BM25([row[4] for row in bullet_rows])

    raw: list[BulletScore] = []
    for order, (section, entry, bid, skills, _terms) in enumerate(bullet_rows):
        lexical = texts.score(query, order) + CONTEXT_FIELD_WEIGHT * contexts.score(
            query, context_index[entry.id]
        )
        bonus, matched = skill_bonus(skills, jd_skills)
        raw.append(
            BulletScore(
                bullet_id=bid,
                entry_id=entry.id,
                section=section,
                order=order,
                score=_round(lexical + bonus),
                lexical=_round(lexical),
                skill_bonus=_round(bonus),
                matched_skills=tuple(matched),
            )
        )

    if reranker is not None and raw:
        raw = _rerank(raw, bullet_rows, parts, reranker)

    bullets = {s.bullet_id: s for s in raw}
    by_entry: dict[str, list[float]] = {}
    for s in raw:
        by_entry.setdefault(s.entry_id, []).append(s.score)
    entry_scores: dict[str, float] = {}
    for kind, item in entries:
        scores = sorted(by_entry.get(item.id, []), reverse=True)
        if scores:
            value = scores[0] + ENTRY_SECONDARY_WEIGHT * sum(scores[1:3])
        else:
            own = canonical_skills(_entry_tags(item), entry_context(item), vocab)
            bonus, _ = skill_bonus(own, jd_skills)
            context = contexts.score(query, context_index[item.id])
            if kind in ("publications", "skills"):
                context *= CONTEXT_FIELD_WEIGHT
            value = context + bonus
        entry_scores[item.id] = _round(value)
    return Ranking(bullets=bullets, entries=entry_scores, jd_skills=jd_skills)


def _rerank(
    raw: list[BulletScore],
    rows: list[tuple[BulletSection, BulletEntry, str, list[str], list[str]]],
    parts: list[WeightedText],
    reranker: DenseReranker,
) -> list[BulletScore]:
    """Blend normalized lexical scores with dense similarity (only reorders bullets)."""
    query = "\n".join(p.text for p in parts if p.weight >= WEIGHT_NICE) or "\n".join(
        p.text for p in parts
    )
    docs = [next(b.text for b in entry.bullets if b.id == bid) for _, entry, bid, _, _ in rows]
    sims = reranker.similarities(query, docs)
    if len(sims) != len(raw):
        raise ValueError("dense re-ranker returned the wrong number of similarities")
    top = max(s.score for s in raw) or 1.0
    out: list[BulletScore] = []
    for s, sim in zip(raw, sims, strict=True):
        blended = (1 - DENSE_ALPHA) * (s.score / top) + DENSE_ALPHA * min(max(sim, 0.0), 1.0)
        out.append(
            BulletScore(
                bullet_id=s.bullet_id,
                entry_id=s.entry_id,
                section=s.section,
                order=s.order,
                score=_round(blended * top),
                lexical=s.lexical,
                skill_bonus=s.skill_bonus,
                matched_skills=s.matched_skills,
            )
        )
    return out


# --- Optional dense re-ranking (extra "ml") -----------------------------------------------

DEFAULT_DENSE_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def dense_available() -> bool:
    """True if ``sentence-transformers`` is importable (``uv sync --extra ml``)."""
    return importlib.util.find_spec("sentence_transformers") is not None


class SentenceTransformerReranker:
    """Cosine similarity from a sentence-transformers model, mapped to [0, 1].

    ``local_files_only=True`` never downloads: loading fails if the model is not cached.
    """

    def __init__(
        self, model_name: str = DEFAULT_DENSE_MODEL, *, local_files_only: bool = True
    ) -> None:
        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(
            model_name, device="cpu", local_files_only=local_files_only
        )

    def similarities(self, query: str, docs: Sequence[str]) -> list[float]:
        if not docs:
            return []
        vectors = self._model.encode(
            [query, *docs], normalize_embeddings=True, convert_to_numpy=True
        )
        q = vectors[0]
        return [float((1.0 + float(q @ v)) / 2.0) for v in vectors[1:]]


@lru_cache(maxsize=1)
def get_dense_reranker() -> DenseReranker | None:
    """The process-wide dense re-ranker, or ``None`` if the ``ml`` extra is absent or the model
    is not already in the local cache. Never downloads a model and never raises."""
    if not dense_available():
        return None
    try:
        return SentenceTransformerReranker(local_files_only=True)
    except Exception:  # model missing / offline / incompatible: lexical ranking still works
        logger.warning("dense re-ranker unavailable; using lexical ranking only", exc_info=True)
        return None
