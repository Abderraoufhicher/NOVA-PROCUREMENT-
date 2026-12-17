// NOVA Procurement resource catalogue. Each resource maps to a generic REST
// collection under /api/<kebab-name> (e.g. purchase_requests ->
// /api/purchase-requests); domain actions live on dedicated endpoints and are
// wired in App.jsx. Field types: text|number|money|date|datetime|select|
// textarea|checkbox|email|tel|url|password.
const T = (name, o = {}) => ({ name, type: 'text', ...o });
const N = (name, o = {}) => ({ name, type: 'number', ...o });
const M = (name, o = {}) => ({ name, type: 'money', ...o });
const D = (name, o = {}) => ({ name, type: 'date', ...o });
const DT = (name, o = {}) => ({ name, type: 'datetime', ...o });
const S = (name, options, o = {}) => ({ name, type: 'select', options, ...o });
const TA = (name, o = {}) => ({ name, type: 'textarea', ...o });
const CB = (name, o = {}) => ({ name, type: 'checkbox', ...o });
const ST = (options) => S('status', options);

export const ROLES = ['admin', 'full_access', 'access', 'requester', 'approver', 'purchaser', 'auditor'];

// Permission each view needs; '*' = any signed-in user. A user object may carry
// an explicit permissions[] array (from the API) which wins over role defaults.
export const VIEW_PERMISSIONS = {
  dashboard: '*', tenders: 'tenders.read', tasks: 'tasks.read',
  partners: 'partners.read', contracts: 'contracts.read', analytics: 'analytics.read',
  inventory: 'inventory.read', catalogs: 'catalogs.read',
  'purchase-requests': 'purchase_requests.read', 'purchase-orders': 'purchase_orders.read',
  developer: '*',
  payables: 'payables.read', projects: 'projects.read', assets: 'assets.read',
  warehouses: 'warehouses.read', documents: 'documents.read', messages: '*',
  import: 'import.run', settings: 'settings.read',
};
const ALL = Object.values(VIEW_PERMISSIONS).filter((p) => p !== '*')
  .concat(['purchase_requests.approve', 'purchase_orders.create', 'tenders.award',
    'payables.pay', 'settings.write', 'users.write']);
export const ROLE_PERMISSIONS = {
  admin: ALL,
  full_access: ALL,
  access: ALL.filter((p) => p !== 'settings.write'),
  purchaser: ['tenders.read', 'tasks.read', 'partners.read', 'contracts.read', 'analytics.read',
    'inventory.read', 'catalogs.read', 'purchase_requests.read', 'purchase_orders.read',
    'purchase_orders.create', 'payables.read', 'payables.pay', 'projects.read', 'assets.read',
    'warehouses.read', 'documents.read', 'import.run'],
  approver: ['tasks.read', 'partners.read', 'contracts.read', 'analytics.read',
    'purchase_requests.read', 'purchase_requests.approve', 'purchase_orders.read',
    'projects.read', 'documents.read'],
  requester: ['tasks.read', 'catalogs.read', 'purchase_requests.read', 'inventory.read', 'documents.read'],
  auditor: ALL.filter((p) => p.endsWith('.read')),
};
export function can(user, permission) {
  if (!permission || permission === '*') return true;
  if (!user) return false;
  const explicit = user.permissions || user.permission_list;
  if (Array.isArray(explicit) && explicit.length) {
    return explicit.includes('*') || explicit.includes(permission)
      || explicit.includes(permission.split('.')[0] + '.*');
  }
  const role = user.role || 'requester';
  return (ROLE_PERMISSIONS[role] || []).includes(permission);
}
export const canView = (user, view) => can(user, VIEW_PERMISSIONS[view] || '*');

export const MODULES = {
  tenders: { group: 'sourcing', icon: '⚖', actions: ['publish', 'close', 'award'], fields: [
    T('title', { required: true }), T('reference'), S('tender_type', ['open', 'invited', 'rfq', 'rfp', 'auction', 'framework']),
    S('category', ['goods', 'services', 'works', 'consulting', 'it', 'logistics', 'other']),
    N('department_id'), N('project_id'), M('estimated_value'), T('currency'),
    DT('published_at'), DT('submission_deadline'), DT('opening_at'), N('lots_count'),
    ST(['draft', 'published', 'clarification', 'evaluation', 'awarded', 'cancelled', 'closed']),
    TA('description'), TA('requirements'), TA('notes')] },
  bids: { group: 'sourcing', icon: '✉', actions: ['evaluate', 'award_bid', 'reject_bid'], fields: [
    N('tender_id', { required: true }), N('partner_id', { required: true }), T('reference'),
    M('bid_amount'), T('currency'), N('delivery_days'), N('validity_days'),
    N('technical_score'), N('commercial_score'), N('total_score'), CB('compliant'),
    DT('submitted_at'), ST(['draft', 'submitted', 'under_review', 'shortlisted', 'awarded', 'rejected', 'withdrawn']),
    TA('notes')] },
  tasks: { group: 'work', icon: '☑', actions: ['complete_task'], fields: [
    T('title', { required: true }), S('task_type', ['approval', 'sourcing', 'receiving', 'payment', 'contract', 'inventory', 'other']),
    S('priority', ['low', 'medium', 'high', 'critical']), T('assignee_name'), N('assignee_id'),
    S('entity_type', ['purchase_request', 'purchase_order', 'tender', 'contract', 'invoice', 'project', 'other']),
    N('entity_id'), D('due_date'), DT('completed_at'),
    ST(['open', 'in_progress', 'waiting', 'completed', 'cancelled', 'overdue']), TA('description'), TA('notes')] },
  partners: { group: 'partners', icon: '🤝', fields: [
    T('name', { required: true }), T('code'), S('partner_type', ['supplier', 'vendor', 'contractor', 'consultant', 'manufacturer', 'distributor', 'other']),
    T('legal_name'), T('tax_id', { sensitive: true }), T('registration_number', { sensitive: true }),
    T('email', { type: 'email' }), T('phone', { type: 'tel' }), T('website', { type: 'url' }),
    T('city'), T('country'), N('payment_terms_days'), M('credit_limit', { sensitive: true }),
    T('currency'), N('rating'), CB('preferred'), CB('blacklisted'),
    ST(['active', 'pending', 'inactive', 'suspended', 'blocked']), TA('address'), TA('notes')] },
  partner_contacts: { group: 'partners', icon: '👤', fields: [
    N('partner_id', { required: true }), T('name', { required: true }), T('job_title'),
    T('email', { type: 'email' }), T('phone', { type: 'tel' }), CB('is_primary'),
    S('contact_role', ['sales', 'support', 'finance', 'management', 'technical', 'other']),
    ST(['active', 'inactive']), TA('notes')] },
  partner_evaluations: { group: 'partners', icon: '★', fields: [
    N('partner_id', { required: true }), D('evaluation_date'), T('evaluator_name'),
    N('quality_score'), N('delivery_score'), N('price_score'), N('service_score'), N('overall_score'),
    S('recommendation', ['preferred', 'approved', 'conditional', 'not_recommended']),
    ST(['draft', 'submitted', 'approved']), TA('strengths'), TA('weaknesses'), TA('notes')] },
  contracts: { group: 'partners', icon: '§', actions: ['activate_contract', 'terminate_contract'], fields: [
    T('title', { required: true }), T('contract_number'), N('partner_id'), N('tender_id'),
    S('contract_type', ['supply', 'services', 'framework', 'maintenance', 'consulting', 'lease', 'other']),
    D('start_date'), D('end_date'), D('renewal_date'), CB('auto_renew'), N('notice_days'),
    M('value_amount', { sensitive: true }), M('spent_amount'), T('currency'),
    ST(['draft', 'under_review', 'active', 'expiring', 'expired', 'terminated', 'renewed']),
    TA('terms'), TA('notes')] },
  products: { group: 'inventory', icon: '🧱', fields: [
    T('name', { required: true }), T('sku'), T('barcode'), N('group_id'), N('partner_id'),
    T('unit'), M('unit_price'), M('cost_price', { sensitive: true }), T('currency'),
    N('reorder_level'), N('lead_time_days'), CB('track_stock'), CB('is_asset'),
    ST(['active', 'inactive', 'discontinued']), TA('description'), TA('notes')] },
  product_groups: { group: 'inventory', icon: '🗂', fields: [
    T('name', { required: true }), T('code'), N('parent_id'), T('category'),
    ST(['active', 'inactive']), TA('description')] },
  stock_levels: { group: 'inventory', icon: '📦', fields: [
    N('product_id', { required: true }), N('warehouse_id', { required: true }),
    N('quantity_on_hand'), N('quantity_reserved'), N('quantity_available'), N('min_level'), N('max_level'),
    T('location_code'), DT('last_counted_at'), ST(['in_stock', 'low_stock', 'out_of_stock', 'overstock']), TA('notes')] },
  catalogs: { group: 'inventory', icon: '📖', fields: [
    T('name', { required: true }), N('partner_id'), S('catalog_type', ['internal', 'supplier', 'framework', 'punchout']),
    D('valid_from'), D('valid_until'), T('currency'), CB('is_default'),
    ST(['draft', 'active', 'expired', 'archived']), TA('description')] },
  catalog_items: { group: 'inventory', icon: '🏷', fields: [
    N('catalog_id', { required: true }), N('product_id'), T('name', { required: true }), T('sku'),
    M('price'), T('currency'), T('unit'), N('min_quantity'), N('lead_time_days'),
    ST(['active', 'inactive']), TA('description')] },
  purchase_requests: { group: 'buying', icon: '📝', actions: ['approve', 'reject', 'submit_request', 'archive_request'], fields: [
    T('title', { required: true }), T('reference'), N('requester_id'), T('requester_name'),
    N('department_id'), N('cost_center_id'), N('branch_id'), N('project_id'), N('warehouse_id'),
    S('priority', ['low', 'medium', 'high', 'urgent']), D('needed_by'), M('estimated_total'), T('currency'),
    S('request_type', ['goods', 'services', 'capex', 'opex', 'maintenance', 'other']),
    ST(['draft', 'submitted', 'pending_approval', 'approved', 'rejected', 'converted', 'cancelled', 'archived']),
    TA('justification'), TA('description'), TA('notes')] },
  purchase_request_items: { group: 'buying', icon: '•', fields: [
    N('purchase_request_id', { required: true }), N('product_id'), T('name', { required: true }),
    T('sku'), N('quantity'), T('unit'), M('estimated_price'), M('line_total'), T('currency'),
    N('partner_id'), D('needed_by'), ST(['pending', 'approved', 'rejected', 'ordered', 'received']), TA('notes')] },
  purchase_orders: { group: 'buying', icon: '🛒', actions: ['send_order', 'confirm_order', 'cancel_order', 'archive_order'], fields: [
    T('reference'), N('partner_id'), N('purchase_request_id'), N('contract_id'), N('warehouse_id'),
    N('department_id'), N('project_id'), D('order_date'), D('expected_delivery_date'),
    M('subtotal'), M('tax_amount'), M('discount_amount'), M('total_amount'), T('currency'),
    S('payment_terms', ['prepaid', 'net_15', 'net_30', 'net_45', 'net_60', 'cod', 'milestone']),
    ST(['draft', 'pending_approval', 'approved', 'sent', 'confirmed', 'partially_received', 'received', 'invoiced', 'closed', 'cancelled', 'archived']),
    TA('delivery_address'), TA('terms'), TA('notes')] },
  purchase_order_items: { group: 'buying', icon: '•', fields: [
    N('purchase_order_id', { required: true }), N('product_id'), T('name', { required: true }),
    T('sku'), N('quantity'), N('received_quantity'), T('unit'), M('unit_price'), M('line_total'),
    N('tax_rate'), ST(['pending', 'partially_received', 'received', 'returned', 'cancelled']), TA('notes')] },
  receivings: { group: 'buying', icon: '📥', fields: [
    T('reference'), N('purchase_order_id'), N('warehouse_id'), T('received_by'), DT('received_at'),
    N('items_count'), S('condition', ['good', 'damaged', 'partial', 'rejected']),
    ST(['draft', 'recorded', 'inspected', 'accepted', 'rejected']), TA('notes')] },
  purchase_returns: { group: 'buying', icon: '↩', fields: [
    T('reference'), N('purchase_order_id'), N('partner_id'), N('warehouse_id'),
    S('reason', ['damaged', 'wrong_item', 'quality', 'over_delivery', 'expired', 'other']),
    DT('requested_at'), DT('returned_at'), M('refund_amount'), T('currency'),
    ST(['requested', 'authorized', 'shipped', 'received_by_supplier', 'refunded', 'rejected', 'cancelled']), TA('notes')] },
  ap_invoices: { group: 'finance', icon: '🧾', actions: ['approve_invoice', 'pay_invoice'], fields: [
    T('invoice_number', { required: true }), N('partner_id'), N('purchase_order_id'), N('contract_id'),
    D('issue_date'), D('due_date'), M('subtotal'), M('tax_amount'), M('total_amount'), M('paid_amount'),
    T('currency'), CB('three_way_matched'),
    ST(['draft', 'received', 'under_review', 'approved', 'partially_paid', 'paid', 'overdue', 'disputed', 'cancelled']), TA('notes')] },
  ap_receipts: { group: 'finance', icon: '💳', fields: [
    T('reference'), N('ap_invoice_id'), N('partner_id'), D('payment_date'), M('amount'), T('currency'),
    S('payment_method', ['bank_transfer', 'card', 'cash', 'cheque', 'wallet', 'other']),
    T('transaction_reference'), ST(['pending', 'recorded', 'cleared', 'failed', 'refunded']), TA('notes')] },
  projects: { group: 'projects', icon: '🏗', fields: [
    T('name', { required: true }), T('code'), N('department_id'), T('manager_name'),
    D('start_date'), D('end_date'), M('budget_amount'), M('estimated_amount'), M('spent_amount'),
    M('committed_amount'), T('currency'),
    ST(['planned', 'active', 'on_hold', 'completed', 'cancelled']), TA('description'), TA('notes')] },
  project_estimates: { group: 'projects', icon: '∑', fields: [
    N('project_id', { required: true }), T('title', { required: true }),
    S('estimate_type', ['materials', 'labor', 'equipment', 'services', 'contingency', 'other']),
    M('estimated_amount'), M('actual_amount'), T('currency'), D('estimate_date'),
    ST(['draft', 'approved', 'revised', 'closed']), TA('notes')] },
  project_spends: { group: 'projects', icon: '↗', fields: [
    N('project_id', { required: true }), T('title', { required: true }),
    S('spend_type', ['purchase_order', 'invoice', 'expense', 'contract', 'other']),
    N('purchase_order_id'), N('ap_invoice_id'), M('amount'), T('currency'), D('spend_date'),
    ST(['committed', 'actual', 'paid', 'cancelled']), TA('notes')] },
  fixed_assets: { group: 'projects', icon: '🏭', fields: [
    T('name', { required: true }), T('asset_tag'), N('product_id'), N('warehouse_id'), N('branch_id'),
    T('serial_number', { sensitive: true }), D('purchase_date'), M('purchase_cost', { sensitive: true }),
    M('current_value'), N('useful_life_years'), S('depreciation_method', ['straight_line', 'declining_balance', 'units_of_production', 'none']),
    T('assigned_to'), T('location'), ST(['active', 'in_maintenance', 'idle', 'disposed', 'lost', 'retired']), TA('notes')] },
  warehouses: { group: 'warehouse', icon: '🏬', fields: [
    T('name', { required: true }), T('code'), N('branch_id'), T('city'), T('country'),
    T('manager_name'), T('phone', { type: 'tel' }), N('capacity_sqm'), CB('is_default'),
    ST(['active', 'inactive', 'full']), TA('address'), TA('notes')] },
  warehouse_transfers: { group: 'warehouse', icon: '🔀', actions: ['ship_transfer', 'receive_transfer'], fields: [
    T('reference'), N('from_warehouse_id', { required: true }), N('to_warehouse_id', { required: true }),
    N('product_id'), N('quantity'), DT('requested_at'), DT('shipped_at'), DT('received_at'),
    ST(['draft', 'requested', 'approved', 'in_transit', 'received', 'cancelled']), TA('notes')] },
  write_offs: { group: 'warehouse', icon: '✎', actions: ['approve_write_off'], fields: [
    T('reference'), N('warehouse_id'), N('product_id'), N('quantity'), M('value_amount'), T('currency'),
    S('reason', ['damaged', 'expired', 'lost', 'obsolete', 'theft', 'other']), D('write_off_date'),
    T('approved_by'), ST(['draft', 'pending_approval', 'approved', 'rejected', 'posted']), TA('notes')] },
  inventorizations: { group: 'warehouse', icon: '🔢', actions: ['complete_count'], fields: [
    T('title', { required: true }), N('warehouse_id'), D('count_date'), T('counted_by'),
    N('items_counted'), N('discrepancies_count'), M('variance_value'), T('currency'),
    ST(['planned', 'in_progress', 'completed', 'approved', 'cancelled']), TA('notes')] },
  documents: { group: 'admin', icon: '🗂', fields: [
    T('title', { required: true }),
    S('category', ['contract', 'invoice', 'quotation', 'purchase_order', 'delivery_note', 'certificate', 'policy', 'other']),
    S('entity_type', ['purchase_request', 'purchase_order', 'tender', 'contract', 'partner', 'invoice', 'project', 'other']),
    N('entity_id'), T('document_number'), D('issue_date'), D('expiry_date'),
    T('file_url', { type: 'url' }), T('file_name'), ST(['draft', 'active', 'expired', 'archived']), TA('description')] },
  messages: { group: 'admin', icon: '💬', fields: [
    T('subject', { required: true }), TA('body'), T('sender_name'), T('recipient_name'),
    S('entity_type', ['purchase_request', 'purchase_order', 'tender', 'contract', 'partner', 'other']),
    N('entity_id'), ST(['unread', 'read', 'sent', 'archived']), DT('sent_at')] },
  notifications: { group: 'admin', icon: '🔔', fields: [
    T('title', { required: true }), TA('message'),
    S('channel', ['in_app', 'email', 'sms', 'whatsapp']), ST(['unread', 'read', 'sent', 'failed']),
    T('recipient_name'), TA('link')] },
  approvals: { group: 'admin', icon: '✔', actions: ['approve', 'reject'], fields: [
    T('title', { required: true }),
    S('entity_type', ['purchase_request', 'purchase_order', 'tender', 'contract', 'invoice', 'write_off', 'other']),
    N('entity_id'), M('amount'), T('currency'), T('requested_by'), T('approver_name'), N('level'),
    ST(['pending', 'approved', 'rejected', 'cancelled', 'escalated']), TA('notes')] },
  departments: { group: 'organization', icon: '🏢', fields: [
    T('name', { required: true }), T('code'), T('manager_name'), N('branch_id'), N('parent_id'),
    M('budget_amount'), T('currency'), ST(['active', 'inactive']), TA('description')] },
  cost_centers: { group: 'organization', icon: '◎', fields: [
    T('name', { required: true }), T('code'), N('department_id'), M('budget_amount'), M('spent_amount'),
    T('currency'), ST(['active', 'inactive']), TA('description')] },
  branches: { group: 'organization', icon: '📍', fields: [
    T('name', { required: true }), T('code'), T('city'), T('country'), T('manager_name'),
    T('phone', { type: 'tel' }), T('email', { type: 'email' }), CB('is_head_office'),
    ST(['active', 'inactive']), TA('address')] },
  users: { group: 'organization', icon: '👥', fields: [
    T('name', { required: true }), T('email', { type: 'email', required: true }),
    T('password', { type: 'password' }), S('role', ROLES), N('department_id'), N('branch_id'),
    T('phone', { type: 'tel' }), T('job_title'), ST(['active', 'inactive', 'pending', 'suspended']), TA('notes')] },
  roles: { group: 'organization', icon: '🔑', fields: [
    T('name', { required: true }), T('code'), TA('permissions'), CB('is_system'),
    ST(['active', 'inactive']), TA('description')] },
  tags: { group: 'organization', icon: '🏷', fields: [
    T('name', { required: true }), T('color'),
    S('entity_type', ['partner', 'product', 'purchase_request', 'purchase_order', 'contract', 'document', 'other']),
    ST(['active', 'inactive']), TA('description')] },
  user_groups: { group: 'organization', icon: '👥', fields: [
    T('name', { required: true }), T('code'), N('members_count'), TA('permissions'),
    ST(['active', 'inactive']), TA('description')] },
};
export const RESOURCE_NAMES = Object.keys(MODULES);
const RESOURCE_ENDPOINTS = {
  bids: 'tender-bids', partner_evaluations: 'supplier-evaluations',
  stock_levels: 'stock-items', catalogs: 'supplier-catalogs',
  ap_invoices: 'supplier-invoices', ap_receipts: 'payments',
  warehouse_transfers: 'stock-transfers', write_offs: 'stock-writeoffs',
};
export const endpointFor = (resource) => '/resources/' +
  (RESOURCE_ENDPOINTS[resource] || resource).replace(/_/g, '-');

// Domain actions use the backend's canonical workflow routes where available.
const ACTION_ROUTES = {
  purchase_requests: {
    submit_request: (id) => `/purchase-requests/${id}/submit`,
    archive_request: (id) => `/purchase-requests/${id}/archive`,
    approve: (id) => `/purchase-requests/${id}/approve`,
    reject: (id) => `/purchase-requests/${id}/reject`,
  },
  purchase_orders: {
    send_order: (id) => `/purchase-orders/${id}/activate`,
    confirm_order: (id) => `/purchase-orders/${id}/activate`,
    cancel_order: (id) => `/purchase-orders/${id}/cancel`,
    archive_order: (id) => `/purchase-orders/${id}/archive`,
  },
  ap_invoices: {
    pay_invoice: (id) => `/accounts-payable/invoices/${id}/pay`,
  },
};
export const actionEndpointFor = (resource, id, action) =>
  ACTION_ROUTES[resource]?.[action]?.(id) || null;
export const GROUPS = [
  { id: 'buying', resources: ['purchase_requests', 'purchase_orders', 'receivings', 'purchase_returns'] },
  { id: 'sourcing', resources: ['tenders', 'bids'] },
  { id: 'partners', resources: ['partners', 'partner_contacts', 'partner_evaluations', 'contracts'] },
  { id: 'inventory', resources: ['products', 'product_groups', 'stock_levels', 'catalogs', 'catalog_items'] },
  { id: 'warehouse', resources: ['warehouses', 'warehouse_transfers', 'write_offs', 'inventorizations'] },
  { id: 'finance', resources: ['ap_invoices', 'ap_receipts'] },
  { id: 'projects', resources: ['projects', 'project_estimates', 'project_spends', 'fixed_assets'] },
  { id: 'work', resources: ['tasks', 'approvals', 'messages', 'notifications', 'documents'] },
  { id: 'organization', resources: ['departments', 'cost_centers', 'branches', 'users', 'roles', 'tags', 'user_groups'] },
];
export const VIEWS = ['dashboard', 'purchase-requests', 'purchase-orders', 'tenders', 'tasks',
  'partners', 'contracts', 'analytics', 'inventory', 'catalogs', 'payables', 'projects',
  'assets', 'warehouses', 'documents', 'messages', 'import', 'settings', 'developer'];
export const VIEW_TABS = {
  tenders: ['tenders', 'bids'],
  partners: ['partners', 'partner_contacts', 'partner_evaluations', 'contracts'],
  contracts: ['contracts'],
  inventory: ['products', 'product_groups', 'stock_levels'],
  catalogs: ['catalogs', 'catalog_items'],
  payables: ['ap_invoices', 'ap_receipts'],
  projects: ['projects', 'project_estimates', 'project_spends'],
  assets: ['fixed_assets'],
  warehouses: ['warehouses', 'warehouse_transfers', 'write_offs', 'inventorizations'],
  documents: ['documents'],
  tasks: ['tasks', 'approvals'],
};
export const REPORT_NAMES = ['spend-by-partner', 'spend-by-department', 'spend-by-category',
  'purchase-request-cycle', 'purchase-order-status', 'tender-outcomes', 'contract-expiry',
  'inventory-value', 'payables-aging', 'project-spend', 'savings', 'approval-times'];
export const IMPORT_KINDS = ['partners', 'products', 'purchase_requests', 'purchase_orders'];
