type Intent = {
  namespace: string;
  target: { resource: string; name: string };
  permissions: (
    | { verb: "scale"; min_replicas: number; max_replicas: number }
    | { verb: "restart" }
    | { verb: "set_image"; container: string; images: string[] }
    | { verb: "set_config"; key: string; values: string[] }
    | {
        verb: "set_selector";
        selector: Record<string, string>;
        backend: string;
      }
  )[];
};

type Proposal = {
  namespace: string;
  resource: string;
  name: string;
  verb: string;
  arguments: Record<string, unknown>;
};

type Resolution = {
  target?: { name: string; uid: string } | null;
  candidates?: { name: string; uid: string }[];
};

export function PolicyComparison({
  intent,
  proposal,
  resolution,
}: {
  intent: Intent;
  proposal?: Proposal;
  resolution?: Resolution;
}) {
  return (
    <>
      <div className="scope-comparison">
        <dl>
          <dt>Confirmed authorization</dt>
          <dd>
            {intent.target.resource}/{intent.target.name}
          </dd>
          <dd className="muted">{intent.namespace}</dd>
          <dd>
            {intent.permissions
              .map(({ verb }) => verb.replaceAll("_", " "))
              .join(", ")}
          </dd>
          {intent.permissions.map((p) => {
            switch (p.verb) {
              case "scale":
                return (
                  <dd key={p.verb}>
                    Replicas{" "}
                    {p.min_replicas === p.max_replicas
                      ? p.min_replicas
                      : `${p.min_replicas}–${p.max_replicas}`}
                  </dd>
                );
              case "restart":
                return <dd key={p.verb}>One rollout restart</dd>;
              case "set_image":
                return (
                  <dd key={p.verb}>
                    {p.container} → {p.images.join(", ")}
                  </dd>
                );
              case "set_config":
                return (
                  <dd key={p.verb}>
                    {p.key} → {p.values.join(", ")}
                  </dd>
                );
              case "set_selector":
                return (
                  <dd key={p.verb}>
                    {JSON.stringify(p.selector)} → {p.backend}
                  </dd>
                );
            }
          })}
        </dl>
        <dl>
          <dt>Proposed action</dt>
          {proposal ? (
            <>
              <dd>
                {proposal.resource}/{proposal.name}
              </dd>
              <dd className="muted">{proposal.namespace}</dd>
              <dd>{proposal.verb.replaceAll("_", " ")}</dd>
              {Object.entries(proposal.arguments).map(([key, value]) => (
                <dd key={key}>
                  {key.replaceAll("_", " ")}{" "}
                  {typeof value === "object"
                    ? JSON.stringify(value)
                    : String(value)}
                </dd>
              ))}
            </>
          ) : (
            <dd className="muted">No proposal yet</dd>
          )}
        </dl>
      </div>
      {!!resolution?.candidates?.length && (
        <div className="resolver-chain">
          <small>Multiple eligible targets</small>
          {resolution.candidates.map(({ name, uid }) => (
            <span key={uid}>
              <code title={uid}>{name}</code>
            </span>
          ))}
        </div>
      )}
    </>
  );
}
