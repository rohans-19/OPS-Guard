import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Event } from "../events";

export default function ReplicaChart({ events }: { events: Event[] }) {
  const points = events.flatMap((event) => {
    if (event.event !== "cluster" && event.event !== "verification") return [];
    const checkout = event.state?.deployments?.find(
      (deployment: { name: string }) => deployment.name === "checkout-api",
    );
    return checkout
      ? [
          {
            seconds: Number((event.elapsed_ms / 1000).toFixed(1)),
            desired: checkout.desired,
            ready: checkout.ready,
          },
        ]
      : [];
  });
  return (
    <div
      className="replica-chart"
      aria-label="Observed Checkout replica counts"
    >
      <div className="chart-heading">
        <div>
          <h3>Checkout replicas</h3>
          <small>Independent Kubernetes observer</small>
        </div>
        <div className="chart-legend">
          <span>● Ready</span>
          <span>– – Desired</span>
        </div>
      </div>
      {!points.length ? (
        <div className="chart-empty">
          Replica counts appear when the cluster returns its first observation.
        </div>
      ) : (
        <ResponsiveContainer width="100%" height={178}>
          <LineChart
            data={points}
            margin={{ top: 10, right: 15, bottom: 6, left: 0 }}
          >
            <CartesianGrid stroke="var(--line)" vertical={false} />
            <XAxis
              type="number"
              dataKey="seconds"
              tickFormatter={(value) => `${value}s`}
              domain={["dataMin", (max: number) => max + 1]}
              tick={{ fill: "var(--mute)", fontSize: 11 }}
            />
            <YAxis
              allowDecimals={false}
              width={28}
              tick={{ fill: "var(--mute)", fontSize: 11 }}
            />
            <Tooltip
              labelFormatter={(value) => `${value}s since run start`}
              contentStyle={{
                background: "var(--surface)",
                borderColor: "var(--line)",
              }}
            />
            <Line
              type="stepAfter"
              name="Desired"
              dataKey="desired"
              stroke="var(--chart-desired)"
              strokeDasharray="5 4"
              dot={false}
              isAnimationActive={false}
            />
            <Line
              type="stepAfter"
              name="Ready"
              dataKey="ready"
              stroke="var(--accent)"
              strokeWidth={2}
              dot={{ r: 2.5 }}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      )}
    </div>
  );
}
