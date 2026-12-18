// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { describe, expect, it } from 'vitest';
import { safeHttpUrl } from '../../utils/safeUrl';

describe('safeHttpUrl (28.5)', () => {
  it('keeps http and https URLs', () => {
    expect(safeHttpUrl('https://site.example/hosts/1')).toBe('https://site.example/hosts/1');
    expect(safeHttpUrl('http://10.0.0.5:8080/x')).toBe('http://10.0.0.5:8080/x');
  });

  it('drops script and other schemes', () => {
    expect(safeHttpUrl('javascript:alert(1)//')).toBeUndefined();
    expect(safeHttpUrl(' JavaScript:alert(1)')).toBeUndefined();
    expect(safeHttpUrl('data:text/html,<script>alert(1)</script>')).toBeUndefined();
    expect(safeHttpUrl('file:///etc/passwd')).toBeUndefined();
  });

  it('drops empty and unparsable values', () => {
    expect(safeHttpUrl(null)).toBeUndefined();
    expect(safeHttpUrl('')).toBeUndefined();
    expect(safeHttpUrl('not a url')).toBeUndefined();
  });
});
