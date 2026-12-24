import { useEffect, useState } from "react";
import { ApiError, api } from "./api";
import { ErrorBox, Loading } from "./components/ui";
import { Compare } from "./pages/Compare";
import { Dataset } from "./pages/Dataset";
import { Login } from "./pages/Login";
import { MigrationDetail } from "./pages/MigrationDetail";
import { Migrations } from "./pages/Migrations";
import { Run } from "./pages/Run";
import { href, useRoute } from "./router";
import type { Me } from "./types";

const PROJECT_KEY = "wmm.project";

export function App() {
  const route = useRoute();
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(!!api.token);
  const [project, setProject] = useState<string>(() => sessionStorage.getItem(PROJECT_KEY) ?? "");

  function loadMe() {
    if (!api.token) {
      setLoading(false);
      return;
    }
    setLoading(true);
    api.me().then(
      (m) => {
        setMe(m);
        const slugs = m.projects.map((p) => p.project.slug);
        setProject((current) => (slugs.includes(current) ? current : slugs[0] ?? ""));
        setLoading(false);
      },
      (err: unknown) => {
        if (!(err instanceof ApiError && err.status === 401)) setError(err);
        setMe(null);
        setLoading(false);
      },
    );
  }

  useEffect(loadMe, []);
  useEffect(() => { if (project) sessionStorage.setItem(PROJECT_KEY, project); }, [project]);

  if (loading) return <main className="page"><Loading /></main>;
  if (!me || !api.token) return <Login onLoggedIn={loadMe} />;

  const role = me.projects.find((p) => p.project.slug === project)?.role;

  return (
    <>
      <a className="skip" href="#main">Skip to content</a>
      <header className="topbar">
        <span className="brand">Model Migration</span>
        <nav aria-label="Main">
          <a href={href("migrations")} aria-current={route.page.startsWith("migration") ? "page" : undefined}>Migrations</a>
          <a href={href("compare")} aria-current={route.page === "compare" ? "page" : undefined}>Compare runs</a>
        </nav>
        <label className="project-select">Project
          <select value={project} onChange={(e) => setProject(e.target.value)}>
            {me.projects.map((p) => <option key={p.project.slug} value={p.project.slug}>{p.project.name}</option>)}
          </select>
        </label>
        <span className="user">{me.user?.email ?? `API key (${me.api_key_project})`}{role ? ` · ${role}` : ""}</span>
        <button type="button" className="link" onClick={() => void api.logout().finally(() => setMe(null))}>Sign out</button>
      </header>
      <ErrorBox error={error} />
      {!project ? <main className="page" id="main"><p>You are not a member of any project.</p></main>
        : route.page === "migration" && route.id ? <MigrationDetail project={project} id={route.id} />
        : route.page === "run" && route.id ? <Run project={project} id={route.id} />
        : route.page === "dataset" && route.id ? <Dataset project={project} id={route.id} />
        : route.page === "compare" ? <Compare project={project} id={route.id} />
        : <Migrations project={project} />}
    </>
  );
}
