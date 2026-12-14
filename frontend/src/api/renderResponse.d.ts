import type { RenderHistoryItem, RenderReadiness } from "./render";

export function isRenderReadinessResponse(value: unknown): value is RenderReadiness;
export function isRenderHistoryResponse(value: unknown): value is { items: RenderHistoryItem[] };
export function isSubtitleReviewResponse(value: unknown): value is import("./render").SubtitleReviewState;
export function readRenderResponse(response: Promise<Response> | Response): Promise<unknown>;
