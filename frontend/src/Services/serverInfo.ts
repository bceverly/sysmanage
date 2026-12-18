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
