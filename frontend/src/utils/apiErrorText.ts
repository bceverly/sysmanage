// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The server's own explanation of a refused request, or the caller's generic
// text when there is none (ROADMAP 28.16, G1).  Handlers used to show
// "Failed to request agent update" for a 409 whose detail said exactly why
// ("The agent on x does not support 'update_agent' ..."): the server already
// translated that sentence, so it is what the operator should read.

interface ErrorShape {
    response?: {
        data?: unknown;
    };
}

const fromDetail = (detail: unknown): string | null => {
    if (typeof detail === 'string' && detail.trim()) {
        return detail;
    }
    if (Array.isArray(detail)) {
        // FastAPI validation errors: [{msg, loc, ...}, ...]
        const parts = detail
            .map((item) => (item && typeof item === 'object' ? (item as { msg?: unknown }).msg : item))
            .filter((msg): msg is string => typeof msg === 'string' && msg.trim() !== '');
        return parts.length ? parts.join('; ') : null;
    }
    if (detail && typeof detail === 'object') {
        const { message, detail: inner } = detail as { message?: unknown; detail?: unknown };
        if (typeof message === 'string' && message.trim()) {
            return message;
        }
        return fromDetail(inner);
    }
    return null;
};

/** The refusal text the server sent with ``error``, or ``null``. */
export const serverErrorDetail = (error: unknown): string | null => {
    const data = (error as ErrorShape | null | undefined)?.response?.data;
    if (typeof data === 'string') {
        return data.trim() ? data : null;
    }
    if (!data || typeof data !== 'object') {
        return null;
    }
    const { detail, message } = data as { detail?: unknown; message?: unknown };
    return fromDetail(detail) ?? (typeof message === 'string' && message.trim() ? message : null);
};

/** The server's refusal text when it sent one, else ``fallback``. */
export const apiErrorText = (error: unknown, fallback: string): string =>
    serverErrorDetail(error) ?? fallback;

export default apiErrorText;
