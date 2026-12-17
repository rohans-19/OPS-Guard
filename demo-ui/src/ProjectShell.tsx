import { lazy, Suspense, useEffect, useState } from "react";
import {
  Activity,
  BookOpen,
  ChartNoAxesCombined,
  FileText,
  LayoutDashboard,
  Play,
  Shield,
} from "lucide-react";
import { EvaluationPages } from "./components/EvaluationPages";
import { About, HowToUse, Overview } from "./components/ProjectPages";

const LiveDemo = lazy(() => import("./App"));

const navigation = [
  { page: "overview", label: "Overview", icon: LayoutDashboard },
  { page: "demo", label: "Live Demo", icon: Play },
  { page: "metrics", label: "Metrics", icon: ChartNoAxesCombined },
  { page: "logs", label: "Run Logs", icon: FileText },
  { page: "how-to-use", label: "How to Use", icon: BookOpen },
  { page: "about", label: "About", icon: Activity },
] as const;

function route() {
  const [section, id] = window.location.hash.slice(1).split("/");
  const page =
    navigation.find((item) => item.page === section)?.page ?? "overview";
  const runId =
    page === "logs" && /^demo-[0-9a-f]{12}$/.test(id ?? "") ? id : undefined;
  return { page, runId };
}

export default function ProjectShell() {
  const [{ page, runId }, setRoute] = useState(route);
  const [demoOpened, setDemoOpened] = useState(page === "demo");
  useEffect(() => {
    const navigate = () => {
      const next = route();
      if (next.page === "demo") setDemoOpened(true);
      setRoute(next);
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);
  useEffect(() => {
    document.documentElement.dataset.theme =
      localStorage.getItem("opsguard-theme") === "light" ? "light" : "dark";
  }, []);
  useEffect(() => {
    const label = navigation.find((item) => item.page === page)?.label;
    document.title = `OpsGuard · ${label}`;
  }, [page]);

  return (
    <>
      <nav className="project-nav" aria-label="Project navigation">
        <div className="project-nav-inner">
          <a href="#overview" className="project-wordmark">
            <Shield size={20} aria-hidden /> OpsGuard
          </a>
          <div className="project-nav-links">
            {navigation.map(({ page: key, label, icon: Icon }) => (
              <a
                key={key}
                href={`#${key}`}
                aria-current={page === key ? "page" : undefined}
              >
                <Icon size={15} aria-hidden />
                <span>{label}</span>
              </a>
            ))}
          </div>
        </div>
      </nav>
      {(demoOpened || page === "demo") && (
        <div hidden={page !== "demo"}>
          <Suspense
            fallback={
              <main className="project-main" role="status">
                Loading live demo…
              </main>
            }
          >
            <LiveDemo />
          </Suspense>
        </div>
      )}
      {page !== "demo" && (
        <main className="project-main">
          {page === "overview" && <Overview />}
          {(page === "metrics" || page === "logs") && (
            <EvaluationPages page={page} runId={runId} />
          )}
          {page === "how-to-use" && <HowToUse />}
          {page === "about" && <About />}
        </main>
      )}
    </>
  );
}
