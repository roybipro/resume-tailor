import { useEffect, useRef } from "react";
import { Link, NavLink, Route, Routes, useLocation } from "react-router-dom";

import ApplicationDetail from "./routes/ApplicationDetail";
import Applications from "./routes/Applications";
import CoverLetter from "./routes/CoverLetter";
import Dashboard from "./routes/Dashboard";
import Match from "./routes/Match";
import NewJob from "./routes/NewJob";
import Onboarding from "./routes/Onboarding";
import ProfileEditor from "./routes/ProfileEditor";
import Settings from "./routes/Settings";
import Tailored from "./routes/Tailored";
import TailorReview from "./routes/TailorReview";

function NotFound() {
  return (
    <section aria-labelledby="nf-heading">
      <h1 id="nf-heading">Page not found</h1>
      <p>
        <Link to="/">Back to the dashboard</Link>
      </p>
    </section>
  );
}

export default function App() {
  const { pathname } = useLocation();
  const first = useRef(true);

  // Move focus to the page heading on route change so screen-reader and keyboard
  // users land at the top of the new content (skipped on the initial load).
  useEffect(() => {
    const heading = document.querySelector<HTMLElement>("main h1");
    const text = heading?.textContent?.trim();
    document.title = text ? `${text} – Resume Tailor` : "Resume Tailor";
    if (first.current) {
      first.current = false;
      return;
    }
    if (heading) {
      heading.tabIndex = -1;
      heading.focus();
    }
  }, [pathname]);

  return (
    <>
      <a className="skip-link" href="#main">
        Skip to main content
      </a>
      <header className="site-header">
        <Link to="/" className="brand">
          Resume Tailor
        </Link>
        <nav aria-label="Primary">
          <ul className="nav-list">
            <li>
              <NavLink to="/" end>
                Dashboard
              </NavLink>
            </li>
            <li>
              <NavLink to="/onboarding">Upload resume</NavLink>
            </li>
            <li>
              <NavLink to="/jobs/new">New job</NavLink>
            </li>
            <li>
              <NavLink to="/applications">Applications</NavLink>
            </li>
            <li>
              <NavLink to="/settings">Settings</NavLink>
            </li>
          </ul>
        </nav>
      </header>
      <main id="main" tabIndex={-1}>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/onboarding" element={<Onboarding />} />
          <Route path="/profiles/new" element={<ProfileEditor />} />
          <Route path="/profiles/:id" element={<ProfileEditor />} />
          <Route path="/jobs/new" element={<NewJob />} />
          <Route path="/jobs/:jobId/match" element={<Match />} />
          <Route path="/tailored/:id" element={<Tailored />} />
          <Route path="/tailored/:id/review" element={<TailorReview />} />
          <Route path="/applications" element={<Applications />} />
          <Route path="/applications/:id" element={<ApplicationDetail />} />
          <Route path="/cover-letters/:id" element={<CoverLetter />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </main>
    </>
  );
}
