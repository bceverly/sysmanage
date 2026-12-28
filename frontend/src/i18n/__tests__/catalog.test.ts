// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { describe, expect, it } from 'vitest';
import en from '../../../public/locales/en/translation.json';
import { CATALOGS, catalogFor } from '../catalog';

describe('catalogFor', () => {
  it.each([
    ['zh_CN', 'zh_CN'],
    ['zh_TW', 'zh_TW'],
    ['zh', 'zh_CN'],
    ['zh-CN', 'zh_CN'],
    ['zh-Hans-CN', 'zh_CN'],
    ['zh-SG', 'zh_CN'],
    ['zh-TW', 'zh_TW'],
    ['zh-HK', 'zh_TW'],
    ['zh-Hant', 'zh_TW'],
    ['zh-Hant-TW', 'zh_TW'],
    ['en-US', 'en'],
    ['pt-BR', 'pt'],
    ['de', 'de'],
    ['AR-sa', 'ar'],
    ['sv-SE', 'en'],
    ['', 'en'],
    [undefined, 'en'],
  ])('%s -> %s', (code, folder) => {
    expect(catalogFor(code)).toBe(folder);
  });

  it('maps every catalog to itself', () => {
    for (const catalog of CATALOGS) {
      expect(catalogFor(catalog)).toBe(catalog);
    }
  });

  it('loads a real catalog from the folder it names', async () => {
    for (const catalog of CATALOGS) {
      const mod = (await import(
        `../../../public/locales/${catalogFor(catalog)}/translation.json`
      )) as { default: Record<string, unknown> };
      expect(Object.keys(mod.default)).toEqual(expect.arrayContaining(Object.keys(en).slice(0, 5)));
    }
  });
});
