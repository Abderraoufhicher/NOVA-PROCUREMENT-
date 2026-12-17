import test from 'node:test';
import assert from 'node:assert/strict';
import { endpointFor, ROLES, can } from '../src/modules.js';

test('generic resources use the backend canonical router and aliases', () => {
  assert.equal(endpointFor('purchase_requests'), '/resources/purchase-requests');
  assert.equal(endpointFor('bids'), '/resources/tender-bids');
  assert.equal(endpointFor('partner_evaluations'), '/resources/supplier-evaluations');
  assert.equal(endpointFor('ap_invoices'), '/resources/supplier-invoices');
  assert.equal(endpointFor('warehouse_transfers'), '/resources/stock-transfers');
});

test('frontend role catalogue matches backend canonical roles', () => {
  assert.deepEqual(ROLES, ['admin', 'full_access', 'access', 'requester', 'approver', 'purchaser', 'auditor']);
  assert.equal(can({ role: 'full_access' }, 'settings.write'), true);
  assert.equal(can({ role: 'purchaser' }, 'purchase_orders.create'), true);
  assert.equal(can({ role: 'auditor' }, 'purchase_orders.create'), false);
  assert.equal(can({ role: 'unknown' }, 'settings.write'), false);
});
