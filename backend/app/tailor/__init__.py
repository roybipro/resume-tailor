"""Tailoring engine (FR-6): retrieval -> selection -> grounded LLM rephrase -> page budget.

Pipeline (see :func:`app.tailor.engine.tailor_resume`):

1. :mod:`app.tailor.retrieval` scores every profile bullet and entry against the JD analysis
   with BM25, a canonical-skill overlap bonus and optional dense re-ranking.
2. :mod:`app.tailor.selection` picks sections, entries, bullets and skills by relevance within
   a slack page budget, ordered by relevance.
3. :mod:`app.tailor.prompts` sends ONLY the selected candidates (and the JD analysis as
   untrusted data) to the LLM, which may select, order and lightly rephrase - never add facts.
4. :mod:`app.tailor.engine` assembles the resume itself, reverts any rephrase that fails
   grounding, drops invalid citations, fits the :mod:`app.tailor.budget` and asserts that
   ``check_citations`` finds no problem.
"""
