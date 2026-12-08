// Rules for other project members' slices (fabric.show_project_slices).
// Those slices are read-only and are addressed by UUID only: their names can
// equal one of the user's own slices, and several views key data by name.
import type { SliceData, SliceSummary } from '../types/fabric';

/** The user's own slices, for views that cache or act on slices by name. */
export function ownSlicesOf(slices: SliceSummary[]): SliceSummary[] {
  return slices.filter((s) => !s.read_only);
}

/** Slice data safe to hand a name-keyed view: never a project member's slice. */
export function ownSliceDataOrNull(sliceData: SliceData | null): SliceData | null {
  return sliceData?.read_only ? null : sliceData;
}

/**
 * Slice a node-level context action targets: the clicked node's own slice
 * when the graph knows it (federated members carry ``slice_id``), otherwise
 * the selected FABRIC slice.
 */
export function actionTargetSliceId(
  elements: Array<Record<string, unknown>> | undefined,
  selectedSliceId: string,
): string {
  const clicked = elements?.[0]?.slice_id;
  return typeof clicked === 'string' && clicked ? clicked : selectedSliceId;
}

/** Context actions allowed on a project member's slice (resolved by UUID). */
const READ_ONLY_ALLOWED_ACTIONS = new Set(['terminal', 'open-client']);

/**
 * Error message when a FABRIC context action must not run because the
 * selected slice belongs to another project member; null when it may run.
 */
export function readOnlyActionError(
  slices: SliceSummary[],
  selectedSliceId: string,
  actionType: string,
): string | null {
  const selected = slices.find((s) => s.id === selectedSliceId);
  if (!selected?.read_only || READ_ONLY_ALLOWED_ACTIONS.has(actionType)) return null;
  return `"${selected.name}" belongs to ${selected.owner_email || 'another project member'} and is read-only in LoomAI.`;
}

/**
 * Slice a table-view context action targets: the row's slice when the action
 * names one (by id, or a name of the user's own slice), otherwise the selected
 * slice. A name never resolves to a project member's slice here.
 */
export function tableActionTargetId(
  slices: SliceSummary[],
  sliceNames: string[] | undefined,
  selectedSliceId: string,
): string {
  const key = sliceNames?.[0];
  if (key) {
    const byId = slices.find((s) => s.id === key);
    if (byId) return byId.id;
    const own = slices.find((s) => !s.read_only && s.name === key);
    if (own) return own.id;
  }
  return selectedSliceId;
}
