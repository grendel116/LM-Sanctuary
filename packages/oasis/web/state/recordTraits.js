// Shared record trait: types that can be placed as refs into the active cell
// (world cell or 3D preview). Single source of truth lives in formSchemaRegistry.js.
import { PLACEABLE_RECORD_TYPES } from '#oasis/state/formSchemaRegistry.js';

export { PLACEABLE_RECORD_TYPES };

export function isPlaceableRecord(rec) {
  return Boolean(rec && PLACEABLE_RECORD_TYPES.has(rec.record_type));
}
