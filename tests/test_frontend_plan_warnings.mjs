import test from 'node:test';
import assert from 'node:assert/strict';
import { getPlanWarnings } from '../frontend/src/utils/planWarnings.ts';

test('getPlanWarnings returns empty array for null, undefined, or legacy plans without warnings', () => {
  assert.deepEqual(getPlanWarnings(null), []);
  assert.deepEqual(getPlanWarnings(undefined), []);
  assert.deepEqual(getPlanWarnings({}), []);
  assert.deepEqual(getPlanWarnings({ warnings: [] }), []);
});

test('getPlanWarnings preserves clear warning text for skipped AI recommendations', () => {
  const warnings = [
    "Skipped AI recommendation 'fill_missing' on column 'quantity': Cannot fill integer column 'quantity' with empty string ''.",
    "Skipped AI recommendation 'unknown_op' on column 'status': Operation 'unknown_op' is not in the deterministic allow-list registry.",
  ];
  assert.deepEqual(getPlanWarnings({ warnings }), warnings);
});

test('getPlanWarnings filters non-string, blank, and duplicate entries', () => {
  const result = getPlanWarnings({
    warnings: ['  dup warning  ', '', '   ', null, 42, 'dup warning', 'unique warning'],
  });
  assert.deepEqual(result, ['dup warning', 'unique warning']);
});
