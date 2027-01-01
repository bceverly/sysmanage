// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useMemo } from 'react';
import type { GridRowId, GridRowSelectionModel } from '@mui/x-data-grid';

// MUI X 8 replaced the DataGrid's array selection model with
// { type: 'include' | 'exclude', ids: Set }.  The pages keep the selected
// row ids as a plain array (length, map, includes...) and convert only at
// the grid: rowSelectionModel={useSelectionModel(ids)} and
// onRowSelectionModelChange={(m) => setIds(selectedIds(m))}.
//
// Every grid that uses these also sets disableRowSelectionExcludeModel, so
// "select all" reports every row id rather than an empty exclude list.

export const toSelectionModel = (ids: readonly GridRowId[]): GridRowSelectionModel => ({
  type: 'include',
  ids: new Set(ids),
});

export function selectedIds<T extends GridRowId = GridRowId>(model: GridRowSelectionModel): T[] {
  return Array.from(model.ids) as T[];
}

// The same model object for the same ids array, so the grid does not
// re-sync its selection on every render of the page.
export const useSelectionModel = (ids: readonly GridRowId[]): GridRowSelectionModel =>
  useMemo(() => toSelectionModel(ids), [ids]);
