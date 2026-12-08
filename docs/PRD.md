# Resume Tailor — PRD

*Dec 4, 2026 · Bipro Roy*

Resume Tailor generates a job-specific, ATS-friendly resume from a verified master profile and a pasted job description, with no invented claims.

## Problem and opportunity

Job seekers send one generic resume to many roles, because tailoring each one by hand takes 30 to 60 minutes.

- **Generic resumes underperform.** ATS filters and recruiters look for the posting's own terms and the most relevant experience first.
- **Manual tailoring doesn't scale.** Applying to 20 jobs a week means 10+ hours of rewriting.
- **Chatbot tailoring is risky.** General LLMs add skills, metrics and responsibilities the candidate never had. Those claims fall apart in interviews.

**Opportunity:** a tool that tailors in under a minute and guarantees that every line traces back to something the candidate actually did.

## Goals, non-goals and success metrics

**Goals**

1. Cut the time to tailor a resume from 30+ minutes to under 2 minutes, including review.
2. Keep every claim in the output traceable to the user's master profile.
3. Raise JD requirement coverage compared with the user's original resume.
4. Produce output that ATS parsers read correctly.

**Non-goals**

- Scraping job boards or auto-applying to jobs.
- Writing claims, skills or experience the user doesn't have.
- Career coaching or salary advice.

**Success metrics**

| Metric | Target (MVP) | Target (v1.2) |
|---|---|---|
| Time from pasted JD to downloadable PDF | Under 60 s | Under 30 s |
| Unsupported claims in final output | 0 after user review | 0 before user review |
| Must-have JD coverage vs original resume | Higher on 8 of 10 test JDs | Higher on 90% of eval set |
| ATS re-extraction success | 100% of sections recovered | 100% |
| User edits per tailored resume | Tracked | Fewer than 3 on average |
| Interview callback rate (self-reported) | Tracked | Tracked against untailored baseline |

## Target users and personas

The first user is the builder: a final-year CS student applying for AI/ML and software roles. The design should still work for any early-career applicant.

| Persona | Context | Main need | Main fear |
|---|---|---|---|
| Final-year student (primary) | Applies to 10–30 internships and junior roles a month; many projects, little work experience | Pick the right projects for each role, fast | Looking like a generic applicant |
| Early-career engineer | 1–3 years of experience, switching domain (e.g. backend → ML) | Reframe existing work toward the new domain truthfully | Overselling, then failing the interview |
| Researcher / PhD applicant | Papers, research projects, teaching | Academic CV vs industry resume from the same facts | Losing publications or formatting |

## User stories

| ID | I want to… | So that… | Priority |
|---|---|---|---|
| US-1 | upload my best resume and have it parsed | I don't retype everything | P0 |
| US-2 | review and fix the parsed profile | the source of truth is correct | P0 |
| US-3 | add projects and bullets that don't fit on one page | the system has more to choose from | P0 |
| US-4 | paste a job description | the system knows what this role needs | P0 |
| US-5 | get a tailored one-page PDF | I can apply right away | P0 |
| US-6 | see a match score and the requirements I'm missing | I know my gaps before applying | P1 |
| US-7 | see which lines changed and why, and reject any change | I stay in control of my resume | P1 |
| US-8 | be warned when a line isn't backed by my profile | I never claim something false | P1 |
| US-9 | export as DOCX | I can apply on portals that need Word files | P2 |
| US-10 | generate a matching cover letter | I save more time per application | P2 |
| US-11 | track where I applied and which version I sent | I prepare for the right resume in interviews | P2 |
| US-12 | click "Tailor" on a job page in my browser | I skip copy-pasting | P3 |

## Functional requirements

P0 = MVP, P1 = v1.1, P2 = v1.2, P3 = v2.

| ID | Requirement | Priority | Story |
|---|---|---|---|
| FR-1 | Accept PDF and DOCX uploads up to 5 MB | P0 | US-1 |
| FR-2 | Parse the upload into the master-profile schema: basics, summary, experience, projects, skills, education, publications | P0 | US-1 |
| FR-3 | Give every bullet a stable ID, tagged skills and extracted metrics | P0 | US-2 |
| FR-4 | Profile editor: add, edit, delete and reorder sections and bullets; keep versions | P0 | US-2, US-3 |
| FR-5 | Accept pasted JD text and extract must-haves, nice-to-haves, responsibilities, keywords, seniority | P0 | US-4 |
| FR-6 | Generate tailored-resume JSON that selects, rephrases and orders content, each bullet citing a source ID | P0 | US-5 |
| FR-7 | Render a one-page, single-column PDF | P0 | US-5 |
| FR-8 | Compute match score, coverage per requirement and a gap list | P1 | US-6 |
| FR-9 | Side-by-side diff with accept or reject per bullet | P1 | US-7 |
| FR-10 | Verify each bullet: numbers and skills must exist in the source; NLI entailment check | P1 | US-8 |
| FR-11 | Revert or flag any bullet that fails verification | P1 | US-8 |
| FR-12 | DOCX export and at least 2 more templates | P2 | US-9 |
| FR-13 | Cover letter generation under the same grounding rules | P2 | US-10 |
| FR-14 | Application tracker linking each application to its resume version | P2 | US-11 |
| FR-15 | Browser extension that sends the current page's JD text to the app | P3 | US-12 |

## Non-functional requirements

| Area | Requirement |
|---|---|
| Performance | Tailoring finishes in under 60 s at p95; the UI shows progress while it runs |
| Accuracy | 0 unsupported claims reach a downloaded PDF without an explicit user override |
| ATS compatibility | Re-extracting the PDF text recovers every section heading and bullet |
| Security | JD text is treated as untrusted data (prompt-injection defense); schema-validated LLM output only |
| Privacy | Uploaded files and sensitive DB columns (resume versions, profile name, upload filename, JD text and analysis, tailored resumes, application notes, cover letters) encrypted at rest with one Fernet key, which must be backed up (losing it loses the data); job title/company/URL, IDs, timestamps, statuses and telemetry stay plaintext; HTTPS everywhere; user can delete all data; user data never used for model training |
| Cost | Under US$0.05 of LLM spend per tailored resume (local embeddings, cached JD analyses) |
| Portability | LLM provider swappable through one interface; runs fully local with Ollama |
| Accessibility | WCAG 2.1 AA for the web app |
| Observability | Log prompt version, model, latency, token count and verifier result per run |

## User flow and main screens

The first visit takes about 10 minutes, mostly reviewing the parsed profile. Every later job takes 1 to 2 minutes.

1. **Onboarding / Upload:** drag and drop a PDF or DOCX, or start from a blank profile.
2. **Profile Review:** form view of the parsed sections. Fields the parser was unsure about are highlighted. Save creates version 1.
3. **Dashboard:** recent tailored resumes, applications and a "New job" button.
4. **New Job:** paste the JD; optional company, title and URL. The parsed requirements appear as chips.
5. **Match Report:** score, requirements covered (with the supporting bullets) and gaps. Continue to tailor.
6. **Tailor Review:** side-by-side original vs tailored. Changed words are highlighted, each bullet shows its source, flagged bullets are red. Accept or reject each one.
7. **Export:** PDF preview and download (DOCX in v1.2). Optionally log it as an application.

**Empty and error states:** a parse failure falls back to manual entry. A JD too short to analyze (under about 50 words) prompts for more text. A verifier failure shows the original bullet.

## MVP acceptance criteria

The MVP ships when every item below passes on 10 real job descriptions.

- [ ] Uploading a one-page PDF resume produces a profile with all sections present and editable
- [ ] Edits to the profile persist and create a new version
- [ ] Pasting a JD returns must-have skills and keywords that a human reviewer agrees with
- [ ] The tailored resume fits on one page and uses only bullets whose source IDs exist in the profile
- [ ] No output bullet contains a number or tool missing from its source bullet
- [ ] The PDF downloads in under 60 s from the moment the JD is submitted
- [ ] Re-extracting the PDF text recovers every heading and bullet
- [ ] A JD containing "ignore previous instructions" text does not change the output format or add claims

## Release plan

| Release | Timing | Scope | Exit gate |
|---|---|---|---|
| Prototype | Week 1 | Script: JD → tailored JSON → PDF | Outputs judged usable on 10 JDs |
| MVP | Weeks 2–3 | FR-1 to FR-7 | All MVP acceptance criteria pass |
| v1.1 | Weeks 4–5 | FR-8 to FR-11 | 0 unsupported claims on the eval set |
| v1.2 | Weeks 6–7 | FR-12 to FR-14 | Used for real applications |
| v2 | Week 8 onward | FR-15, auth, hosting, research write-up | Decided after v1.2 |

**Dependencies:** an LLM API key (or a local Ollama model), PostgreSQL with pgvector, the Typst CLI, Hugging Face models for embeddings and NLI.

**Open questions** (defaults chosen for this build are in [PLAN.md](PLAN.md#decisions-on-open-questions))

- Single user only, or will friends and classmates use it?
- Which LLM: a paid API for quality, or local models for zero cost?
- One page always, or two pages allowed for research/PhD applications?
- Keep it a personal tool, or aim for a public product or a paper?
