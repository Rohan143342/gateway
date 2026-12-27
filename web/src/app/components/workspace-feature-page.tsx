import Link from "next/link";

export type WorkspaceFeature = {
  title: string;
  description: string;
  label?: string;
  status: string;
  statusDetail: string;
  sections: Array<{ title: string; description: string }>;
  related?: Array<{ href: string; label: string }>;
};

export default function WorkspaceFeaturePage({ feature }: { feature: WorkspaceFeature }) {
  return (
    <div className="app-page workspace-feature-page">
      <div className="page-heading">
        <div>
          <p className="workspace-eyebrow">WORKSPACE</p>
          <h1>{feature.title}</h1>
          <p className="page-lede">{feature.description}</p>
        </div>
        <button className="btn" type="button" disabled aria-disabled="true">Unavailable</button>
      </div>

      <nav className="feature-tabs" aria-label={`${feature.title} sections`}>
        <a href="#overview" aria-current="page">Overview</a>
        <button type="button" disabled aria-disabled="true" title="Not available yet">Configuration</button>
        <button type="button" disabled aria-disabled="true" title="Not available yet">Activity</button>
      </nav>

      <section id="overview" className="feature-status-panel" aria-labelledby="feature-status-title">
        <div className="feature-status-icon" aria-hidden="true">↗</div>
        <div>
          {feature.label && <span className="workspace-beta feature-label">{feature.label}</span>}
          <h2 id="feature-status-title">{feature.status}</h2>
          <p>{feature.statusDetail}</p>
        </div>
      </section>

      <div className="feature-section-grid">
        {feature.sections.map((section) => (
          <section className="card feature-info-card" key={section.title}>
            <h2>{section.title}</h2>
            <p>{section.description}</p>
            <span className="feature-availability">Not connected</span>
          </section>
        ))}
      </div>

      {feature.related?.length ? (
        <section className="feature-related" aria-label="Related pages">
          <h2>Related</h2>
          <div className="action-row">
            {feature.related.map((item) => <Link className="btn btn-secondary" href={item.href} key={item.href}>{item.label}</Link>)}
          </div>
        </section>
      ) : null}
    </div>
  );
}
