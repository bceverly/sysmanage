// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// GET /api/v1/server-info with the signed-in user's token.  Before sign-in
// the server answers with the product name only (ROADMAP 28.5, 2026-12-18);
// the role, version, edition and engines need the token, which a bare
// fetch() does not send.

export const fetchServerInfo = (): Promise<Response> => {
  const token = localStorage.getItem('bearer_token');
  return token
    ? fetch('/api/v1/server-info', { headers: { Authorization: `Bearer ${token}` } })
    : fetch('/api/v1/server-info');
};

/**
 * Is this server a federation coordinator?  Only a coordinator has sites:
 * anywhere else GET /federation/sites answers 409 (a setting, not a fault),
 * which the browser logged on every page load (2026-12-19).  True when the
 * role cannot be read, so the caller's own request still decides.
 */
export const isFederationCoordinator = async (): Promise<boolean> => {
  try {
    const response = await fetchServerInfo();
    if (!response.ok) return true;
    const info = (await response.json()) as { federation_role?: string };
    return info.federation_role === undefined || info.federation_role === 'coordinator';
  } catch {
    return true;
  }
};
