/**
 * @local/dsh-gfl-voice
 * Zero-dependency Cordis plugin for DeepSeek Harness (dsh).
 * Registers the `{{sessionId}}` systemPrompt variable so AGENTS.md rules can
 * achieve per-session chat_mode and memory isolation.
 */

export const name = "dsh-gfl-voice";

/**
 * Safely extract the current session ID from an AssembleContext.
 * Falls back to "default" when no agent/session is bound.
 * @param {any} context
 * @returns {string}
 */
function resolveSessionId(context) {
  try {
    const raw =
      context?.agent?.session?.id ??
      context?.agent?.session?.header?.id ??
      context?.session?.id ??
      context?.sessionId;
    if (typeof raw === "string" && raw.trim().length > 0) {
      return raw.trim();
    }
  } catch {
    // ignore and fall back to "default"
  }
  return "default";
}

/**
 * Cordis plugin entrypoint.
 * Uses soft `ctx.inject(["systemPrompt"], ...)` so profiles without systemPrompt
 * still boot cleanly.
 * @param {any} ctx
 */
export function apply(ctx) {
  ctx.inject(["systemPrompt"], (scope) => {
    scope.systemPrompt.variable("sessionId", (context) => resolveSessionId(context));
  });
}

export default {
  name,
  apply,
};
