import { useEffect, useId, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";

import {
  ApiError,
  createProfile,
  getProfile,
  listVersions,
  replaceProfile,
} from "../api/client";
import type { Bullet, MasterProfile, VersionSummary } from "../api/types";
import { ErrorAlert, formatDate } from "../components/common";
import { useLoad } from "../components/useLoad";

type NormProfile = Required<MasterProfile>;
type SectionKey = "experience" | "projects" | "skills" | "education" | "publications";
type Entry = Record<string, unknown> & { bullets?: Bullet[]; needs_review?: boolean };

interface FieldDef {
  key: string;
  label: string;
  list?: boolean;
}

interface SectionDef {
  key: SectionKey;
  title: string;
  noun: string;
  fields: FieldDef[];
  bullets: boolean;
}

const SECTIONS: SectionDef[] = [
  {
    key: "experience",
    title: "Experience",
    noun: "position",
    bullets: true,
    fields: [
      { key: "company", label: "Company" },
      { key: "title", label: "Job title" },
      { key: "location", label: "Location" },
      { key: "start", label: "Start" },
      { key: "end", label: "End" },
    ],
  },
  {
    key: "projects",
    title: "Projects",
    noun: "project",
    bullets: true,
    fields: [
      { key: "name", label: "Project name" },
      { key: "role", label: "Role" },
      { key: "url", label: "URL" },
      { key: "start", label: "Start" },
      { key: "end", label: "End" },
      { key: "technologies", label: "Technologies (comma separated)", list: true },
    ],
  },
  {
    key: "skills",
    title: "Skills",
    noun: "skill group",
    bullets: false,
    fields: [
      { key: "category", label: "Category" },
      { key: "items", label: "Skills (comma separated)", list: true },
    ],
  },
  {
    key: "education",
    title: "Education",
    noun: "education entry",
    bullets: true,
    fields: [
      { key: "institution", label: "Institution" },
      { key: "degree", label: "Degree" },
      { key: "field", label: "Field of study" },
      { key: "start", label: "Start" },
      { key: "end", label: "End" },
      { key: "gpa", label: "GPA" },
    ],
  },
  {
    key: "publications",
    title: "Publications",
    noun: "publication",
    bullets: false,
    fields: [
      { key: "title", label: "Title" },
      { key: "authors", label: "Authors (comma separated)", list: true },
      { key: "venue", label: "Venue" },
      { key: "year", label: "Year" },
      { key: "url", label: "URL" },
    ],
  },
];

export function normalizeProfile(p: Partial<MasterProfile> | null | undefined): NormProfile {
  return {
    schema_version: 1,
    basics: {
      name: p?.basics?.name ?? "",
      email: p?.basics?.email ?? null,
      phone: p?.basics?.phone ?? null,
      location: p?.basics?.location ?? null,
      links: p?.basics?.links ?? [],
    },
    summary: p?.summary ?? null,
    experience: (p?.experience ?? []).map(normEntry),
    projects: (p?.projects ?? []).map(normEntry),
    skills: p?.skills ?? [],
    education: (p?.education ?? []).map(normEntry),
    publications: p?.publications ?? [],
  } as NormProfile;
}

function normEntry<T extends { bullets?: Bullet[] }>(e: T): T {
  return {
    ...e,
    bullets: (e.bullets ?? []).map((b) => ({
      ...b,
      skills: b.skills ?? [],
      metrics: b.metrics ?? [],
    })),
  };
}

function blankEntry(section: SectionDef): Entry {
  const entry: Entry = { id: "", needs_review: false };
  for (const f of section.fields) entry[f.key] = f.list ? [] : "";
  if (section.bullets) entry.bullets = [];
  return entry;
}

function blankBullet(): Bullet {
  return { id: "", text: "", skills: [], metrics: [], confidence: 1, needs_review: false };
}

function moveItem<T>(items: T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta;
  if (target < 0 || target >= items.length) return items;
  const copy = [...items];
  const [item] = copy.splice(index, 1);
  copy.splice(target, 0, item as T);
  return copy;
}

function replaceAt<T>(items: T[], index: number, value: T): T[] {
  return items.map((item, i) => (i === index ? value : item));
}

function toList(text: string): string[] {
  return text
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

// ---- small form controls ---------------------------------------------------------------------

function TextField({
  label,
  value,
  onChange,
  type = "text",
}: {
  label: string;
  value: string | null | undefined;
  onChange: (value: string) => void;
  type?: string;
}) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} type={type} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

/** Comma separated list; committed on blur so typing commas and spaces stays natural. */
function ListField({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string[];
  onChange: (value: string[]) => void;
}) {
  const id = useId();
  const joined = value.join(", ");
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        key={joined}
        defaultValue={joined}
        onBlur={(e) => {
          const next = toList(e.target.value);
          if (next.join(", ") !== joined) onChange(next);
        }}
      />
    </div>
  );
}

function MoveButtons({
  noun,
  index,
  count,
  onMove,
}: {
  noun: string;
  index: number;
  count: number;
  onMove: (delta: -1 | 1) => void;
}) {
  const n = index + 1;
  return (
    <>
      <button
        type="button"
        className="secondary small"
        aria-label={`Move ${noun} ${n} up`}
        aria-disabled={index === 0}
        onClick={() => index > 0 && onMove(-1)}
      >
        <span aria-hidden="true">↑</span> Up
      </button>
      <button
        type="button"
        className="secondary small"
        aria-label={`Move ${noun} ${n} down`}
        aria-disabled={index === count - 1}
        onClick={() => index < count - 1 && onMove(1)}
      >
        <span aria-hidden="true">↓</span> Down
      </button>
    </>
  );
}

// ---- bullets ---------------------------------------------------------------------------------

function BulletEditor({
  bullet,
  index,
  count,
  onChange,
  onMove,
  onDelete,
}: {
  bullet: Bullet;
  index: number;
  count: number;
  onChange: (b: Bullet) => void;
  onMove: (delta: -1 | 1) => void;
  onDelete: () => void;
}) {
  const id = useId();
  const pct = Math.round((bullet.confidence ?? 1) * 100);
  return (
    <li className={`bullet-edit${bullet.needs_review ? " needs-review" : ""}`}>
      {bullet.needs_review && (
        <p className="review-flag">
          <span aria-hidden="true">⚠ </span>
          <strong>Needs review</strong> – the parser was not sure about this bullet.
        </p>
      )}
      <div className="field">
        <label htmlFor={id}>Bullet {index + 1} text</label>
        <textarea
          id={id}
          rows={3}
          value={bullet.text}
          onChange={(e) => onChange({ ...bullet, text: e.target.value })}
        />
      </div>
      <ListField
        label={`Bullet ${index + 1} skills (comma separated)`}
        value={bullet.skills ?? []}
        onChange={(skills) => onChange({ ...bullet, skills })}
      />
      <p className="muted">
        Parser confidence: {pct}%{bullet.id ? ` · ID: ${bullet.id}` : ""}
      </p>
      {bullet.needs_review && (
        <label className="check">
          <input
            type="checkbox"
            checked={false}
            onChange={() => onChange({ ...bullet, needs_review: false })}
          />{" "}
          Mark bullet {index + 1} as reviewed
        </label>
      )}
      <div className="button-row">
        <MoveButtons noun="bullet" index={index} count={count} onMove={onMove} />
        <button
          type="button"
          className="danger small"
          aria-label={`Delete bullet ${index + 1}`}
          onClick={onDelete}
        >
          Delete
        </button>
      </div>
    </li>
  );
}

// ---- entries ---------------------------------------------------------------------------------

function EntryEditor({
  section,
  entry,
  index,
  count,
  onChange,
  onMove,
  onDelete,
  announce,
}: {
  section: SectionDef;
  entry: Entry;
  index: number;
  count: number;
  onChange: (e: Entry) => void;
  onMove: (delta: -1 | 1) => void;
  onDelete: () => void;
  announce: (message: string) => void;
}) {
  const first = section.fields[0];
  const heading = (first && String(entry[first.key] ?? "").trim()) || `New ${section.noun}`;
  const bullets = entry.bullets ?? [];
  const setBullets = (next: Bullet[]) => onChange({ ...entry, bullets: next });

  return (
    <fieldset className={`entry-edit${entry.needs_review ? " needs-review" : ""}`}>
      <legend>
        {section.title} {index + 1}: {heading}
      </legend>
      {entry.needs_review && (
        <p className="review-flag">
          <span aria-hidden="true">⚠ </span>
          <strong>Needs review</strong> – check the details of this {section.noun}.{" "}
          <button
            type="button"
            className="secondary small"
            onClick={() => onChange({ ...entry, needs_review: false })}
          >
            Mark {section.noun} {index + 1} as reviewed
          </button>
        </p>
      )}
      <div className="field-grid">
        {section.fields.map((f) =>
          f.list ? (
            <ListField
              key={f.key}
              label={f.label}
              value={(entry[f.key] as string[] | undefined) ?? []}
              onChange={(v) => onChange({ ...entry, [f.key]: v })}
            />
          ) : (
            <TextField
              key={f.key}
              label={f.label}
              value={entry[f.key] as string | null | undefined}
              onChange={(v) => onChange({ ...entry, [f.key]: v })}
            />
          ),
        )}
      </div>

      {section.bullets && (
        <div>
          <h3>Bullets</h3>
          {bullets.length === 0 && <p className="muted">No bullets yet.</p>}
          <ol className="bullet-list">
            {bullets.map((b, i) => (
              <BulletEditor
                key={i}
                bullet={b}
                index={i}
                count={bullets.length}
                onChange={(nb) => setBullets(replaceAt(bullets, i, nb))}
                onMove={(d) => {
                  setBullets(moveItem(bullets, i, d));
                  announce(`Moved bullet ${i + 1} ${d === -1 ? "up" : "down"} to position ${i + 1 + d}.`);
                }}
                onDelete={() => setBullets(bullets.filter((_, j) => j !== i))}
              />
            ))}
          </ol>
          <button
            type="button"
            className="secondary"
            onClick={() => setBullets([...bullets, blankBullet()])}
          >
            Add bullet to {section.noun} {index + 1}
          </button>
        </div>
      )}

      <div className="button-row">
        <MoveButtons noun={section.noun} index={index} count={count} onMove={onMove} />
        <button
          type="button"
          className="danger small"
          aria-label={`Delete ${section.noun} ${index + 1}`}
          onClick={onDelete}
        >
          Delete {section.noun}
        </button>
      </div>
    </fieldset>
  );
}

// ---- the editor ------------------------------------------------------------------------------

interface EditorProps {
  initial: NormProfile;
  initialName: string;
  profileId?: string;
  initialVersion?: number;
  upload?: { upload_id: string; filename?: string; content_type?: string };
  warnings?: string[];
}

function Editor({
  initial,
  initialName,
  profileId,
  initialVersion,
  upload,
  warnings = [],
}: EditorProps) {
  const navigate = useNavigate();
  const [profile, setProfile] = useState<NormProfile>(initial);
  const [name, setName] = useState(initialName);
  const [note, setNote] = useState("");
  const [version, setVersion] = useState(initialVersion);
  const [versions, setVersions] = useState<VersionSummary[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!profileId) return;
    let active = true;
    listVersions(profileId).then(
      (v) => active && setVersions(v),
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, [profileId]);

  const setSection = (key: SectionKey, entries: Entry[]) =>
    setProfile((p) => ({ ...p, [key]: entries }) as NormProfile);

  async function onSave() {
    setSaving(true);
    setError(null);
    setMessage("Saving…");
    try {
      if (profileId) {
        const saved = await replaceProfile(profileId, profile, note);
        setVersion(saved.current_version.version_number);
        setProfile(normalizeProfile(saved.current_version.data));
        setNote("");
        setMessage(`Saved as version ${saved.current_version.version_number}.`);
        setVersions(await listVersions(profileId));
      } else {
        const saved = await createProfile({
          profile,
          name:
            name.trim() ||
            (profile.basics.name.trim() ? `${profile.basics.name.trim()}'s profile` : "My profile"),
          upload_id: upload?.upload_id,
          filename: upload?.filename,
          content_type: upload?.content_type,
        });
        navigate(`/profiles/${saved.id}`);
      }
    } catch (err) {
      setMessage("");
      setError(
        err instanceof ApiError
          ? `Could not save: ${err.message}`
          : "Could not save. Please try again.",
      );
    } finally {
      setSaving(false);
    }
  }

  const basics = profile.basics;
  const setBasics = (patch: Partial<NormProfile["basics"]>) =>
    setProfile((p) => ({ ...p, basics: { ...p.basics, ...patch } }));
  const links = basics.links ?? [];

  return (
    <div>
      <h1>{profileId ? `Review profile${version ? ` (version ${version})` : ""}` : "Review your new profile"}</h1>
      <p>
        Check each section, fix anything the parser got wrong and save. Items marked{" "}
        <span className="review-flag">
          <span aria-hidden="true">⚠ </span>Needs review
        </span>{" "}
        were uncertain.
      </p>
      {warnings.length > 0 && (
        <section aria-labelledby="warnings-heading" className="alert alert-warn">
          <h2 id="warnings-heading">Parser warnings</h2>
          <ul>
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </section>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void onSave();
        }}
        aria-label="Profile editor"
      >
        {!profileId && (
          <TextField label="Profile name (optional)" value={name} onChange={setName} />
        )}

        <section aria-labelledby="section-basics" className="editor-section">
          <h2 id="section-basics">Basics</h2>
          <div className="field-grid">
            <TextField label="Full name" value={basics.name} onChange={(v) => setBasics({ name: v })} />
            <TextField
              label="Email"
              type="email"
              value={basics.email}
              onChange={(v) => setBasics({ email: v })}
            />
            <TextField label="Phone" value={basics.phone} onChange={(v) => setBasics({ phone: v })} />
            <TextField
              label="Location"
              value={basics.location}
              onChange={(v) => setBasics({ location: v })}
            />
          </div>
          <h3>Links</h3>
          {links.map((l, i) => (
            <div className="field-grid link-row" key={i}>
              <TextField
                label={`Link ${i + 1} label`}
                value={l.label}
                onChange={(v) => setBasics({ links: replaceAt(links, i, { ...l, label: v }) })}
              />
              <TextField
                label={`Link ${i + 1} URL`}
                value={l.url}
                onChange={(v) => setBasics({ links: replaceAt(links, i, { ...l, url: v }) })}
              />
              <button
                type="button"
                className="danger small"
                aria-label={`Delete link ${i + 1}`}
                onClick={() => setBasics({ links: links.filter((_, j) => j !== i) })}
              >
                Delete
              </button>
            </div>
          ))}
          <button
            type="button"
            className="secondary"
            onClick={() => setBasics({ links: [...links, { label: "", url: "" }] })}
          >
            Add link
          </button>
        </section>

        <section aria-labelledby="section-summary" className="editor-section">
          <h2 id="section-summary">Summary</h2>
          <div className="field">
            <label htmlFor="summary">Professional summary</label>
            <textarea
              id="summary"
              rows={4}
              value={profile.summary ?? ""}
              onChange={(e) => setProfile((p) => ({ ...p, summary: e.target.value }))}
            />
          </div>
        </section>

        {SECTIONS.map((section) => {
          const entries = profile[section.key] as unknown as Entry[];
          const headingId = `section-${section.key}`;
          return (
            <section key={section.key} aria-labelledby={headingId} className="editor-section">
              <h2 id={headingId}>{section.title}</h2>
              {entries.length === 0 && <p className="muted">No {section.title.toLowerCase()} yet.</p>}
              {entries.map((entry, i) => (
                <EntryEditor
                  key={i}
                  section={section}
                  entry={entry}
                  index={i}
                  count={entries.length}
                  onChange={(e) => setSection(section.key, replaceAt(entries, i, e))}
                  onMove={(d) => {
                    setSection(section.key, moveItem(entries, i, d));
                    setMessage(
                      `Moved ${section.noun} ${i + 1} ${d === -1 ? "up" : "down"} to position ${i + 1 + d}.`,
                    );
                  }}
                  onDelete={() => setSection(section.key, entries.filter((_, j) => j !== i))}
                  announce={setMessage}
                />
              ))}
              <button
                type="button"
                className="secondary"
                onClick={() => setSection(section.key, [...entries, blankEntry(section)])}
              >
                Add {section.noun}
              </button>
            </section>
          );
        })}

        <div className="save-bar">
          {profileId && (
            <TextField label="Version note (optional)" value={note} onChange={setNote} />
          )}
          <button type="submit" disabled={saving}>
            {profileId ? "Save as new version" : "Save profile"}
          </button>
        </div>
      </form>
      <div role="status" className="live-status">
        {message}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}

      {profileId && (
        <section aria-labelledby="versions-heading">
          <h2 id="versions-heading">Version history</h2>
          {versions.length === 0 ? (
            <p className="muted">No versions loaded.</p>
          ) : (
            <ul className="plain-list">
              {[...versions]
                .sort((a, b) => b.version_number - a.version_number)
                .map((v) => (
                  <li key={v.id}>
                    <strong>Version {v.version_number}</strong>{" "}
                    <span className="muted">
                      {formatDate(v.created_at)}
                      {v.note ? ` · ${v.note}` : ""}
                    </span>
                  </li>
                ))}
            </ul>
          )}
          <p>
            <Link to="/jobs/new" className="button">
              Tailor for a job
            </Link>
          </p>
        </section>
      )}
    </div>
  );
}

interface NewProfileState {
  profile?: Partial<MasterProfile> | null;
  upload_id?: string;
  filename?: string;
  content_type?: string;
  warnings?: string[];
}

function ExistingProfile({ id }: { id: string }) {
  const { data, error, loading } = useLoad(() => getProfile(id));
  if (loading) {
    return (
      <div>
        <h1>Review profile</h1>
        <div role="status" className="live-status">
          Loading profile…
        </div>
      </div>
    );
  }
  if (error || !data) {
    return (
      <div>
        <h1>Review profile</h1>
        <ErrorAlert>{error ?? "Profile not found."}</ErrorAlert>
        <p>
          <Link to="/">Back to the dashboard</Link>
        </p>
      </div>
    );
  }
  return (
    <Editor
      initial={normalizeProfile(data.current_version.data)}
      initialName={data.name}
      profileId={data.id}
      initialVersion={data.current_version.version_number}
    />
  );
}

export default function ProfileEditor() {
  const { id } = useParams();
  const location = useLocation();
  if (id) return <ExistingProfile key={id} id={id} />;
  const state = (location.state ?? {}) as NewProfileState;
  return (
    <Editor
      initial={normalizeProfile(state.profile)}
      initialName=""
      upload={
        state.upload_id
          ? {
              upload_id: state.upload_id,
              filename: state.filename,
              content_type: state.content_type,
            }
          : undefined
      }
      warnings={state.warnings}
    />
  );
}
