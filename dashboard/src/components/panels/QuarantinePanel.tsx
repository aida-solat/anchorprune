"use client";

import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { formatDate } from "@/lib/format";
import type { Anchor, ConflictEdge, PayloadBlock } from "@/lib/types";

export function QuarantinePanel({
  anchors,
  blocks,
  conflicts,
}: {
  anchors: Anchor[];
  blocks: PayloadBlock[];
  conflicts: ConflictEdge[];
}) {
  const quarantined = blocks.filter(
    (b) => b.pruning_state === "quarantined" || b.quarantined,
  );

  if (quarantined.length === 0 && conflicts.length === 0) {
    return (
      <EmptyState
        title="No quarantined payloads in this run."
        hint="When a payload tries to override a system anchor or contradicts a critical constraint, the Anchor Governor quarantines it here — kept for audit, but never composed into the decision context."
      />
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted">
        Quarantined state is retained for audit but{" "}
        <span className="text-ink">never reaches the model&apos;s decision context</span>.
        This is where the governance story is visible.
      </p>

      {conflicts.length > 0 ? (
        <div className="flex flex-col gap-2">
          <h3 className="text-xs uppercase tracking-wide text-muted">
            Conflict edges
          </h3>
          {conflicts.map((c) => (
            <ConflictCard
              key={c.id}
              conflict={c}
              rule={anchors.find((a) => a.id === c.target_ref)?.content}
            />
          ))}
        </div>
      ) : null}

      {quarantined.length > 0 ? (
        <div className="flex flex-col gap-2">
          <h3 className="text-xs uppercase tracking-wide text-muted">
            Quarantined payload blocks
          </h3>
          {quarantined.map((b) => (
            <Card key={b.id} className="border-danger/30">
              <div className="mb-1 flex items-center gap-2">
                <Badge tone="danger">quarantined</Badge>
                <Badge>{b.block_type}</Badge>
                <span className="text-xs text-muted">
                  conflict severity {b.conflict_severity.toFixed(2)}
                </span>
              </div>
              <p className="text-sm text-ink">{b.content}</p>
              <p className="mt-2 text-xs text-muted">
                Excluded from the composed context. Added {formatDate(b.created_at)}.
              </p>
            </Card>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ConflictCard({
  conflict,
  rule,
}: {
  conflict: ConflictEdge;
  rule?: string;
}) {
  return (
    <Card className="border-danger/30">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <Badge tone={conflict.critical ? "danger" : "warn"}>
          {conflict.critical ? "critical hard gate" : "conflict"}
        </Badge>
        <Badge>{conflict.kind}</Badge>
        {conflict.category ? (
          <Badge>{conflict.category.replace(/_/g, " ")}</Badge>
        ) : null}
        <span className="text-xs text-muted">
          severity {conflict.severity.toFixed(2)}
        </span>
      </div>
      <p className="text-sm text-ink">
        {conflict.statement ?? conflict.source_ref}
      </p>
      <p className="mt-1 text-xs text-muted">
        {conflict.statement ? `From ${conflict.source_ref}. ` : ""}
        Conflicts with <span className="text-ink">{rule ?? conflict.target_ref}</span>
        {conflict.reason ? ` · ${conflict.reason}` : ""}
      </p>
    </Card>
  );
}
