"""Skill vocabulary: canonical skill names, their aliases, and an alias matcher.

Matching rules (used by ``facts.extract_skills`` for parser tags, JD skills and the verifier):

* Case-insensitive, except aliases in ``CASE_SENSITIVE_ALIASES`` and any alias of 1-2 chars
  (``Go``, ``R``, ``C``, ``ML``) - those are common English words or letters otherwise.
* Word boundaries are symbol-aware: ``C`` does not match inside ``C++``/``C#``, ``Java`` does
  not match ``JavaScript``, ``Node`` does not match ``Node.js`` (that is its own alias), and
  ``.NET`` does not match inside ``ASP.NET``. Spaces inside multi-word aliases match any
  whitespace run.
* 1-2 char aliases also refuse neighbours ``- & '`` so ``R&D`` and ``C-suite`` do not match.
* At one position the longest alias wins.
"""

import re
from collections.abc import Iterable, Mapping
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.schemas.profile import MasterProfile

# canonical name -> extra aliases (the canonical name is always an alias of itself)
BUILTIN_SKILLS: dict[str, tuple[str, ...]] = {
    # Languages
    "Python": ("Python3",),
    "Java": (),
    "JavaScript": ("JS", "ECMAScript", "ES6"),
    "TypeScript": (),
    "C": (),
    "C++": ("CPP", "C plus plus"),
    "C#": ("C Sharp", "CSharp"),
    "Go": ("Golang",),
    "Rust": (),
    "Ruby": (),
    "PHP": (),
    "Swift": (),
    "Kotlin": (),
    "Scala": (),
    "R": (),
    "MATLAB": (),
    "Julia": (),
    "Perl": (),
    "Haskell": (),
    "Elixir": (),
    "Dart": (),
    "Lua": (),
    "Bash": ("Shell scripting", "shell script", "shell scripts"),
    "PowerShell": (),
    "SQL": (),
    "Objective-C": ("ObjC",),
    "Solidity": (),
    # Frontend
    "HTML": ("HTML5",),
    "CSS": ("CSS3",),
    "React": ("React.js", "ReactJS"),
    "Angular": ("AngularJS", "Angular.js"),
    "Vue.js": ("Vue", "VueJS", "Vue 3"),
    "Svelte": ("SvelteKit",),
    "Next.js": ("NextJS", "Next js"),
    "Nuxt": ("Nuxt.js",),
    "Redux": (),
    "Tailwind CSS": ("Tailwind", "TailwindCSS"),
    "Sass": ("SCSS",),
    "jQuery": (),
    "Webpack": (),
    "Vite": (),
    "Bootstrap": (),
    # Backend / APIs
    "Node.js": ("Node", "NodeJS", "Node js"),
    "Express": ("Express.js", "ExpressJS"),
    "Django": ("Django REST Framework", "DRF"),
    "Flask": (),
    "FastAPI": ("Fast API",),
    "Spring Boot": ("Spring Framework", "SpringBoot"),
    "Ruby on Rails": ("Rails", "RoR"),
    "ASP.NET": ("ASP.NET Core",),
    ".NET": ("dotnet", ".NET Core", ".NET Framework"),
    "Laravel": (),
    "NestJS": ("Nest.js",),
    "GraphQL": (),
    "REST APIs": ("REST", "RESTful", "REST API", "RESTful APIs", "RESTful API"),
    "gRPC": (),
    "WebSockets": ("WebSocket", "Web Sockets"),
    "Celery": (),
    "RabbitMQ": (),
    "Apache Kafka": ("Kafka",),
    "Redis": (),
    "Nginx": (),
    "Microservices": ("microservice", "micro-services"),
    "OAuth": ("OAuth2", "OAuth 2.0"),
    # Databases / storage / search
    "PostgreSQL": ("Postgres", "Postgresql", "psql"),
    "MySQL": (),
    "SQLite": (),
    "MongoDB": ("Mongo",),
    "Cassandra": ("Apache Cassandra",),
    "DynamoDB": ("Amazon DynamoDB",),
    "Elasticsearch": ("Elastic Search", "OpenSearch"),
    "Neo4j": (),
    "Snowflake": (),
    "BigQuery": ("Google BigQuery",),
    "Redshift": ("Amazon Redshift",),
    "Oracle Database": ("Oracle", "Oracle DB"),
    "SQL Server": ("MSSQL", "Microsoft SQL Server", "MS SQL"),
    "Firebase": ("Firestore",),
    "Supabase": (),
    "NoSQL": (),
    "ClickHouse": (),
    "pgvector": (),
    "Pinecone": (),
    "FAISS": (),
    # Cloud / DevOps
    "AWS": ("Amazon Web Services",),
    "GCP": ("Google Cloud", "Google Cloud Platform"),
    "Azure": ("Microsoft Azure",),
    "Docker": ("Docker Compose", "docker-compose"),
    "Kubernetes": ("k8s", "K8S"),
    "Terraform": (),
    "Ansible": (),
    "Helm": (),
    "Jenkins": (),
    "GitHub Actions": (),
    "GitLab CI": ("GitLab CI/CD",),
    "CircleCI": (),
    "CI/CD": ("CICD", "continuous integration", "continuous delivery", "continuous deployment"),
    "Linux": ("Ubuntu",),
    "Git": (),
    "Prometheus": (),
    "Grafana": (),
    "Datadog": (),
    "OpenTelemetry": ("OTel",),
    "AWS Lambda": (),
    "Amazon S3": ("S3", "AWS S3"),
    "Amazon EC2": ("EC2", "AWS EC2"),
    "Serverless": (),
    "Cloudflare": (),
    "Vercel": (),
    "Heroku": (),
    # Data engineering / analytics
    "pandas": (),
    "NumPy": (),
    "SciPy": (),
    "Polars": (),
    "Apache Spark": ("Spark", "Spark SQL"),
    "PySpark": (),
    "Hadoop": ("Apache Hadoop",),
    "Apache Airflow": ("Airflow",),
    "dbt": ("data build tool",),
    "Dask": (),
    "Apache Flink": ("Flink",),
    "Databricks": (),
    "Tableau": (),
    "Power BI": ("PowerBI",),
    "Looker": (),
    "Excel": ("Microsoft Excel", "MS Excel"),
    "Jupyter": ("Jupyter Notebook", "Jupyter Notebooks", "JupyterLab"),
    "Matplotlib": (),
    "Seaborn": (),
    "Plotly": (),
    "ETL": ("ELT", "ETL pipelines"),
    # ML / AI
    "Machine Learning": ("ML",),
    "Deep Learning": (),
    "Artificial Intelligence": ("AI",),
    "NLP": ("Natural Language Processing",),
    "Computer Vision": (),
    "PyTorch": (),
    "TensorFlow": ("TF2",),
    "Keras": (),
    "scikit-learn": ("sklearn", "scikit learn", "scikitlearn"),
    "XGBoost": (),
    "LightGBM": (),
    "Hugging Face": ("HuggingFace", "Hugging Face Transformers"),
    "LangChain": (),
    "LlamaIndex": (),
    "LLMs": ("LLM", "Large Language Models", "Large Language Model"),
    "RAG": ("Retrieval-Augmented Generation", "Retrieval Augmented Generation"),
    "MLflow": (),
    "Weights & Biases": ("W&B", "wandb"),
    "ONNX": (),
    "CUDA": (),
    "OpenCV": (),
    "spaCy": (),
    "NLTK": (),
    "JAX": (),
    "Reinforcement Learning": (),
    "Generative AI": ("GenAI", "Gen AI"),
    "Prompt Engineering": (),
    "MLOps": (),
    "Kubeflow": (),
    "Amazon SageMaker": ("SageMaker", "AWS SageMaker"),
    "Vertex AI": (),
    "Ollama": (),
    "Sentence Transformers": ("sentence-transformers", "SBERT"),
    # Testing
    "pytest": (),
    "Jest": (),
    "Cypress": (),
    "Selenium": (),
    "Playwright": (),
    "JUnit": (),
    "Vitest": (),
    # Mobile
    "Android": (),
    "iOS": (),
    "React Native": (),
    "Flutter": (),
    "SwiftUI": (),
    # Practices / tools
    "Agile": (),
    "Scrum": (),
    "Jira": (),
    "TDD": ("Test-Driven Development", "test driven development"),
    "A/B Testing": ("A/B tests", "A/B test", "AB testing"),
    "System Design": (),
    "Figma": (),
    "Postman": (),
    "LaTeX": (),
}

CASE_SENSITIVE_ALIASES: frozenset[str] = frozenset(
    {
        "Swift",  # "swift response"
        "React",  # "react to"
        "Node",
        "Express",
        "Excel",  # "excel at"
        "Rails",
        "Spark",
        "Helm",  # "at the helm"
        "Jest",  # "in jest"
        "Bootstrap",  # "bootstrapped"
        "Oracle",
        "REST",  # "the rest"
        "RAG",
        "Dart",
        "Julia",
        "Flask",
        "Polars",
        "Serverless",
        "Agile",
        "ETL",
        "ELT",
        "DRF",
        "RoR",
        "Vue",
        "Looker",
        "Android",
    }
)
"""Aliases that only match with exact case (in addition to every alias of length <= 2)."""

_MAX_SKILL_LEN = 80


def _norm(name: str) -> str:
    return " ".join(name.split()).casefold()


def _alias_regex(alias: str, case_sensitive: bool) -> str:
    body = r"\s+".join(re.escape(part) for part in alias.split())
    body = f"(?:{body})" if case_sensitive else f"(?i:{body})"
    lead = r"(?<![\w.])" if alias[0] == "." else r"(?<![\w])"
    tail = r"(?![\w+#])(?!\.\w)"
    if len(alias) <= 2:
        lead = r"(?<![\w&'.\-])"
        tail = r"(?![\w+#&'\-])(?!\.\w)"
    return f"{lead}{body}{tail}"


class SkillVocab:
    """Immutable alias -> canonical-name map with a compiled matcher.

    Use :meth:`default` for the built-in vocabulary and :meth:`from_profile` / :meth:`extend`
    to add the user's own skills (which then count as canonical names of their own).
    """

    def __init__(
        self,
        skills: Mapping[str, Iterable[str]],
        case_sensitive: Iterable[str] = CASE_SENSITIVE_ALIASES,
    ) -> None:
        self._case_sensitive = frozenset(case_sensitive)
        self._canonical: list[str] = []
        self._alias_to_canonical: dict[str, str] = {}
        self._aliases: dict[str, str] = {}  # normalized alias -> alias as written
        for canonical, aliases in skills.items():
            canonical = " ".join(canonical.split())
            if not canonical:
                continue
            self._canonical.append(canonical)
            for alias in (canonical, *aliases):
                alias = " ".join(alias.split())
                key = _norm(alias)
                existing = self._alias_to_canonical.get(key)
                if existing is not None and existing != canonical:
                    raise ValueError(f"alias '{alias}' maps to both '{existing}' and '{canonical}'")
                self._alias_to_canonical[key] = canonical
                self._aliases.setdefault(key, alias)
        self._skills = {c: tuple(a) for c, a in skills.items()}

    @classmethod
    def default(cls) -> "SkillVocab":
        """The built-in vocabulary (cached)."""
        return _default_vocab()

    @classmethod
    def from_profile(
        cls, profile: "MasterProfile", base: "SkillVocab | None" = None
    ) -> "SkillVocab":
        """``base`` (default: built-in) extended with every skill the profile claims."""
        return (base or cls.default()).extend(profile.skill_names())

    def extend(self, names: Iterable[str]) -> "SkillVocab":
        """Return a new vocab where unknown ``names`` become canonical skills of their own.

        Names that already match an alias (any case) are ignored, so "postgres" in a profile
        keeps resolving to "PostgreSQL".
        """
        skills: dict[str, tuple[str, ...]] = dict(self._skills)
        known = set(self._alias_to_canonical)
        for name in names:
            clean = " ".join(name.split())
            if not clean or len(clean) > _MAX_SKILL_LEN or _norm(clean) in known:
                continue
            known.add(_norm(clean))
            skills[clean] = ()
        return SkillVocab(skills, self._case_sensitive)

    @property
    def canonical_names(self) -> list[str]:
        return list(self._canonical)

    def canonical(self, name: str) -> str | None:
        """Canonical name for an alias (case-insensitive lookup), or ``None`` if unknown."""
        return self._alias_to_canonical.get(_norm(name))

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and _norm(name) in self._alias_to_canonical

    def __len__(self) -> int:
        return len(self._canonical)

    def _is_case_sensitive(self, alias: str) -> bool:
        return len(alias) <= 2 or alias in self._case_sensitive

    @cached_property
    def _alternation(self) -> str:
        aliases = sorted(self._aliases.values(), key=lambda a: (-len(a), a))
        return "|".join(_alias_regex(a, self._is_case_sensitive(a)) for a in aliases)

    @cached_property
    def _pattern(self) -> re.Pattern[str]:
        return re.compile(self._alternation)

    @cached_property
    def _suffix_pattern(self) -> re.Pattern[str]:
        return re.compile(f"(?:{self._alternation})[ \\t]$")

    def find(self, text: str) -> list[str]:
        """Canonical names of all skills mentioned in ``text``, deduped, in order of appearance."""
        found: list[str] = []
        for match in self._pattern.finditer(text):
            canonical = self._alias_to_canonical.get(_norm(match.group(0)))
            if canonical is not None and canonical not in found:
                found.append(canonical)
        return found

    def spans(self, text: str) -> list[tuple[int, int, str]]:
        """``(start, end, canonical)`` of every skill mention in ``text``, in order."""
        found: list[tuple[int, int, str]] = []
        for match in self._pattern.finditer(text):
            canonical = self._alias_to_canonical.get(_norm(match.group(0)))
            if canonical is not None:
                found.append((match.start(), match.end(), canonical))
        return found

    def ends_with_skill(self, prefix: str) -> bool:
        """True if ``prefix`` ends with a skill alias plus one space (e.g. ``"Python "``)."""
        return self._suffix_pattern.search(prefix) is not None


@lru_cache(maxsize=1)
def _default_vocab() -> SkillVocab:
    return SkillVocab(BUILTIN_SKILLS)
