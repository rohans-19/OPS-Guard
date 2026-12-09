type Intent = {
  namespace: string;
  target: { resource: string; name: string };
  permissions: { verb: string; min_replicas?: number; max_replicas?: number }[];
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
  const scale = intent.permissions.find(
    (permission) => permission.verb === "scale",
  );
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
          {scale && (
            <dd>
              Replicas{" "}
              {scale.min_replicas === scale.max_replicas
                ? scale.min_replicas
                : `${scale.min_replicas}–${scale.max_replicas}`}
            </dd>
          )}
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
