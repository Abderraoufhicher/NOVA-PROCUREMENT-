import test from 'node:test';
import assert from 'node:assert/strict';
import { endpointFor, actionEndpointFor, ROLES, can } from '../src/modules.js';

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


test('domain actions target backend workflow routes instead of invented endpoints', () => {
  assert.equal(actionEndpointFor('purchase_requests', 12, 'submit_request'),
    '/purchase-requests/12/submit');
  assert.equal(actionEndpointFor('purchase_requests', 12, 'archive_request'),
    '/purchase-requests/12/archive');
  assert.equal(actionEndpointFor('purchase_orders', 7, 'send_order'),
    '/purchase-orders/7/activate');
  assert.equal(actionEndpointFor('purchase_orders', 7, 'cancel_order'),
    '/purchase-orders/7/cancel');
  assert.equal(actionEndpointFor('purchase_orders', 7, 'archive_order'),
    '/purchase-orders/7/archive');
  assert.equal(actionEndpointFor('ap_invoices', 4, 'pay_invoice'),
    '/accounts-payable/invoices/4/pay');
  assert.equal(actionEndpointFor('purchase_requests', 12, 'approve'),
    '/purchase-requests/12/approve');
  assert.equal(actionEndpointFor('ap_invoices', 4, 'pay_invoice'),
    '/accounts-payable/invoices/4/pay');
  assert.equal(actionEndpointFor('tasks', 3, 'complete_task'), null);
});
