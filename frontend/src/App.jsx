import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, App as AntApp, Avatar, Button, ConfigProvider, Descriptions, Divider, Drawer,
  Dropdown, Empty, Form, Input, Layout, Menu, Modal, Progress, Segmented, Select, Space,
  Spin, Statistic, Table, Tag, Tooltip, Typography, theme,
} from 'antd';
import {
  AppstoreOutlined, AuditOutlined, BankOutlined, BellOutlined, CheckCircleOutlined,
  DashboardOutlined, FileAddOutlined, FileTextOutlined, LogoutOutlined, MenuOutlined,
  QuestionCircleOutlined, ReconciliationOutlined, SearchOutlined, SendOutlined,
  SafetyCertificateOutlined, ShopOutlined, SwapOutlined, ThunderboltOutlined, WarningOutlined,
} from '@ant-design/icons';
import { Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom';
import { actions, adminApi, auth, loadWorkspace, login } from './api.js';
import { demo, inr, inrFull } from './data.js';

const { Sider, Header, Content } = Layout;
const { Title, Text, Paragraph } = Typography;

const tokens = {
  colorPrimary: '#2f6fed',
  colorInfo: '#2f6fed',
  colorSuccess: '#35b37e',
  colorWarning: '#e8a33d',
  colorError: '#e5484d',
  colorBgBase: '#0b0f14',
  colorBgLayout: '#0b0f14',
  colorBgContainer: '#10161f',
  colorBgElevated: '#151d29',
  colorBorder: '#232e3d',
  colorBorderSecondary: '#1a2331',
  colorText: '#e8edf4',
  colorTextSecondary: '#9aa7ba',
  colorTextTertiary: '#6b7a8f',
  borderRadius: 6,
  fontFamily: "Inter, -apple-system, 'Segoe UI', Roboto, sans-serif",
  fontSize: 14,
};

/* ---------- small primitives (no cards anywhere) ---------- */

function useReveal() {
  useEffect(() => {
    const els = document.querySelectorAll('.reveal:not(.in)');
    const io = new IntersectionObserver(
      (es) => es.forEach((e) => { if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); } }),
      { threshold: 0.08 },
    );
    els.forEach((el) => io.observe(el));
    return () => io.disconnect();
  });
}

function Section({ title, extra, children, tour, className = '' }) {
  return (
    <section className={`section reveal ${className}`} data-tour={tour}>
      <div className="section-head">
        <h2>{title}</h2>
        {extra}
      </div>
      {children}
    </section>
  );
}

const statusColor = {
  overdue: 'error', review: 'warning', issued: 'processing', part_paid: 'gold',
  paid: 'success', draft: 'default', suggested: 'processing', matched: 'success',
  unmatched: 'error', approved: 'success', sent: 'processing',
};
const StatusTag = ({ value }) => (
  <Tag color={statusColor[value] || 'default'} className="status-tag">
    {String(value || '').replaceAll('_', ' ')}
  </Tag>
);

function KpiStrip({ items, tour }) {
  return (
    <div className="kpi-strip reveal" data-tour={tour} role="list" aria-label="Key figures">
      {items.map((it) => (
        <div className="kpi" role="listitem" key={it.label}>
          <Statistic
            title={it.label}
            value={it.value}
            suffix={it.suffix}
            valueStyle={{ color: it.color, fontSize: 26, fontWeight: 650, letterSpacing: '-0.02em' }}
          />
          {it.note && <div className="kpi-note">{it.note}</div>}
        </div>
      ))}
    </div>
  );
}

function Bars({ rows }) {
  const max = Math.max(...rows.map((r) => r.amount), 1);
  return (
    <div className="bars">
      {rows.map((r, i) => (
        <div className="bar-row" key={r.label}>
          <span className="bar-label">{r.label}</span>
          <span className="bar-track">
            <span
              className={`bar-fill ${r.tone || ''}`}
              style={{ width: `${Math.max(2, (r.amount / max) * 100)}%`, transitionDelay: `${i * 70}ms` }}
            />
          </span>
          <span className="bar-value">{inr(r.amount)}<em>{r.count != null ? ` · ${r.count}` : ''}</em></span>
        </div>
      ))}
    </div>
  );
}

function Columns({ rows }) {
  const max = Math.max(...rows.map((r) => r.amount), 1);
  return (
    <div className="columns" role="img" aria-label="Monthly collections chart">
      {rows.map((r, i) => (
        <div className="col" key={r.month}>
          <span className="col-value">{inr(r.amount)}</span>
          <span className="col-track">
            <span className="col-fill" style={{ height: `${(r.amount / max) * 100}%`, transitionDelay: `${i * 60}ms` }} />
          </span>
          <span className="col-label">{r.month}</span>
        </div>
      ))}
    </div>
  );
}

/* ---------- guided walkthrough ---------- */

const TOUR_STEPS = [
  { target: '[data-tour="kpis"]', title: 'Your money, at a glance', body: 'Outstanding, overdue, days sales outstanding and the review queue — one ruled strip, no card grid.' },
  { target: '[data-tour="ageing"]', title: 'Ageing buckets', body: 'How long invoices have been waiting, against the 45-day MSMED payment mandate.' },
  { target: '[data-tour="risk"]', title: 'Buyer risk', body: 'Explainable scores — every point names its reason, so you know who to chase first.' },
  { target: '[data-tour="nav-extract"]', title: 'Add an invoice', body: 'Paste invoice text; LangChain extraction fills the fields with per-field confidence.' },
  { target: '[data-tour="nav-review"]', title: 'Review queue', body: 'Low-confidence extractions wait here for a human — nothing posts silently.' },
  { target: '[data-tour="nav-recon"]', title: 'Reconciliation', body: 'UPI/bank credits matched to invoices with confidence and reasons. You confirm; webhooks are idempotent.' },
  { target: '[data-tour="nav-followups"]', title: 'Follow-ups', body: 'Escalating reminder drafts from the LangGraph agent. Drafts only — you approve before anything sends.' },
];

function Walkthrough({ open, onClose }) {
  const [step, setStep] = useState(0);
  const [rect, setRect] = useState(null);
  const navigate = useNavigate();
  const location = useLocation();

  const measure = useCallback(() => {
    const el = document.querySelector(TOUR_STEPS[step].target);
    if (el) {
      el.scrollIntoView({ block: 'center', behavior: 'smooth' });
      setTimeout(() => setRect(el.getBoundingClientRect()), 260);
    } else setRect(null);
  }, [step]);

  useEffect(() => { if (open) { setStep(0); } }, [open ]);
  useEffect(() => {
    if (!open) return;
    if (location.pathname !== '/app') navigate('/app');
    const t = setTimeout(measure, 120);
    window.addEventListener('resize', measure);
    return () => { clearTimeout(t); window.removeEventListener('resize', measure); };
  }, [open, step, measure, location.pathname, navigate]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
      if (e.key === 'ArrowRight') setStep((s) => Math.min(s + 1, TOUR_STEPS.length - 1));
      if (e.key === 'ArrowLeft') setStep((s) => Math.max(s - 1, 0));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;
  const current = TOUR_STEPS[step];
  const last = step === TOUR_STEPS.length - 1;
  return (
    <div className="tour-root" role="dialog" aria-modal="true" aria-label="Product walkthrough">
      {rect && (
        <div
          className="tour-spot"
          style={{ top: rect.top - 8, left: rect.left - 8, width: rect.width + 16, height: rect.height + 16 }}
        />
      )}
      <div className="tour-sheet">
        <div className="tour-step-count">Step {step + 1} of {TOUR_STEPS.length}</div>
        <h3>{current.title}</h3>
        <p>{current.body}</p>
        <div className="tour-dots" aria-hidden="true">
          {TOUR_STEPS.map((_, i) => <span key={i} className={i === step ? 'on' : ''} />)}
        </div>
        <Space>
          <Button onClick={onClose}>Skip tour</Button>
          {step > 0 && <Button onClick={() => setStep(step - 1)}>Back</Button>}
          <Button type="primary" autoFocus onClick={() => (last ? onClose() : setStep(step + 1))}>
            {last ? 'Finish' : 'Next'}
          </Button>
        </Space>
      </div>
    </div>
  );
}

/* ---------- landing ---------- */

function Landing() {
  useReveal();
  const rows = demo.invoices.slice(0, 5);
  return (
    <div className="landing">
      <header className="landing-nav">
        <Link to="/" className="brand"><span className="brand-mark">₹</span> Invoice-to-Cash</Link>
        <nav>
          <a href="#workflow">Workflow</a>
          <a href="#proof">Proof</a>
          <Link to="/login">Sign in</Link>
          <Link to="/login"><Button type="primary">Open the console</Button></Link>
        </nav>
      </header>

      <main>
        <section className="hero">
          <div className="hero-copy reveal in">
            <p className="eyebrow">For Indian MSMEs selling on credit</p>
            <h1>Your buyers pay in 73 days.<br />The law says 45.</h1>
            <Paragraph className="hero-sub">
              ₹8.1 lakh crore of MSME money is locked in delayed payments. Invoice-to-Cash
              extracts every invoice, reconciles UPI and bank credits against it, scores
              buyer risk, and drafts the follow-up — so the chase happens before the
              deadline, not after.
            </Paragraph>
            <Space size="middle" wrap>
              <Link to="/login"><Button type="primary" size="large">See the receivables console</Button></Link>
              <a href="#workflow"><Button size="large">How it works</Button></a>
            </Space>
            <div className="hero-figures">
              <div><strong>73 days</strong><span>average invoice clearance</span></div>
              <div><strong>45 days</strong><span>MSMED legal mandate</span></div>
              <div><strong>215/217</strong><span>extraction eval fields</span></div>
            </div>
          </div>

          <div className="hero-ledger reveal in" aria-label="Live receivables preview">
            <div className="ledger-head">
              <span>Shree Ganesh Polymers · receivables</span>
              <span className="ledger-live"><i /> live demo data</span>
            </div>
            <Table
              size="small" pagination={false} rowKey="id" dataSource={rows}
              columns={[
                { title: 'Invoice', dataIndex: 'invoice_number', render: (v) => <span className="mono">{v}</span> },
                { title: 'Buyer', dataIndex: 'buyer_name', width: 230 },
                { title: 'Balance', dataIndex: 'balance', align: 'right', render: (v) => inr(v) },
                { title: 'Status', dataIndex: 'status', render: (v) => <StatusTag value={v} /> },
              ]}
            />
            <div className="ledger-foot">
              <span>Outstanding <strong>{inr(demo.dashboard.outstanding)}</strong></span>
              <span className="danger">Overdue <strong>{inr(demo.dashboard.overdue)}</strong></span>
              <span>DSO <strong>{demo.dashboard.dso_days} days</strong></span>
            </div>
          </div>
        </section>

        <section id="workflow" className="landing-section">
          <h2 className="reveal">One rail from invoice to cash</h2>
          <ol className="workflow">
            {[
              ['Extract', 'Paste or upload invoice text. A LangChain chain pulls GSTIN, HSN, CGST/SGST/IGST and totals with per-field confidence; anything unsure goes to human review.'],
              ['Reconcile', 'Import bank/UPI credits. Matching weighs amount, UTR reference, payer name and date window — with reasons you can audit. Webhooks never double-apply.'],
              ['Score', 'Ageing buckets and explainable buyer-risk scores show exactly whose money is stuck and why.'],
              ['Chase', 'A LangGraph agent drafts escalating reminders up to an MSMED/Samadhaan-ready notice. Drafts only — you approve every send.'],
            ].map(([t, b], i) => (
              <li key={t} className="reveal">
                <span className="workflow-no">{String(i + 1).padStart(2, '0')}</span>
                <div><h3>{t}</h3><p>{b}</p></div>
              </li>
            ))}
          </ol>
        </section>

        <section id="proof" className="landing-section">
          <h2 className="reveal">Built like a product, measured like one</h2>
          <div className="proof-rows">
            {[
              ['Extraction eval', '215/217 fields (99.1%) on 29 gold Indian invoice formats incl. known-hard cases, gated in CI at 90%.'],
              ['Backend', 'Django/DRF + FastAPI AI service, PostgreSQL, Redis/Celery, JWT + RBAC, MCP server.'],
              ['Tests', '406 automated tests — edge-case extraction, reconciliation, security, tenant isolation, eval harness.'],
              ['Honest limits', 'Eval set is small and self-authored; AWS IaC is written, not yet deployed. The README says so.'],
            ].map(([t, b]) => (
              <div className="proof-row reveal" key={t}><h3>{t}</h3><p>{b}</p></div>
            ))}
          </div>
          <div className="landing-cta reveal">
            <Title level={3}>Stop financing your buyers for free.</Title>
            <Link to="/login"><Button type="primary" size="large">Open the console</Button></Link>
          </div>
        </section>
      </main>
      <footer className="landing-foot">
        <span>Invoice-to-Cash AI · MSME receivables</span>
        <span>Demo data is fictional. Delayed-payment figures: Economic Survey / MSME Samadhaan reporting.</span>
      </footer>
    </div>
  );
}

/* ---------- login ---------- */

function Login() {
  const navigate = useNavigate();
  const { message } = AntApp.useApp();
  const [busy, setBusy] = useState(false);

  const submit = async ({ email, password }) => {
    setBusy(true);
    try {
      await login(email, password);
      message.success('Signed in — live API data');
      navigate('/app');
    } catch {
      message.warning('API unreachable or bad credentials — opening labelled demo data instead');
      auth.setDemo();
      navigate('/app');
    } finally { setBusy(false); }
  };

  return (
    <div className="login">
      <section className="login-copy">
        <Link to="/" className="brand"><span className="brand-mark">₹</span> Invoice-to-Cash</Link>
        <h1>Get paid on the<br />45-day clock.</h1>
        <p>Extraction, reconciliation, buyer risk and follow-up drafts for MSMEs selling on credit.</p>
        <div className="hero-figures">
          <div><strong>{inr(demo.dashboard.outstanding)}</strong><span>demo outstanding</span></div>
          <div><strong>{inr(demo.dashboard.overdue)}</strong><span>demo overdue</span></div>
          <div><strong>{demo.dashboard.dso_days} days</strong><span>demo DSO</span></div>
        </div>
      </section>
      <section className="login-form">
        <Title level={3}>Sign in</Title>
        <Text type="secondary">Seeded demo account: owner@demo.in / demo12345</Text>
        <Form layout="vertical" onFinish={submit} initialValues={{ email: 'owner@demo.in', password: 'demo12345' }} requiredMark={false}>
          <Form.Item label="Email" name="email" rules={[{ required: true, type: 'email' }]}>
            <Input size="large" autoComplete="username" />
          </Form.Item>
          <Form.Item label="Password" name="password" rules={[{ required: true }]}>
            <Input.Password size="large" autoComplete="current-password" />
          </Form.Item>
          <Button type="primary" size="large" htmlType="submit" loading={busy} block>Sign in</Button>
        </Form>
        <Divider plain>or</Divider>
        <Button size="large" block onClick={() => { auth.setDemo(); navigate('/app'); }}>
          Explore with demo data
        </Button>
        <Text type="secondary" className="login-note">
          If the Django API is running, sign-in uses live data. Otherwise the console
          opens with clearly labelled demo data.
        </Text>
      </section>
    </div>
  );
}

/* ---------- app shell ---------- */

const NAV = [
  { key: '/app', icon: <DashboardOutlined />, label: 'Dashboard' },
  { key: '/app/invoices', icon: <FileTextOutlined />, label: 'Invoices' },
  { key: '/app/extract', icon: <FileAddOutlined />, label: 'Add invoice', tour: 'nav-extract' },
  { key: '/app/review', icon: <AuditOutlined />, label: 'Review queue', tour: 'nav-review' },
  { key: '/app/reconciliation', icon: <ReconciliationOutlined />, label: 'Reconciliation', tour: 'nav-recon' },
  { key: '/app/followups', icon: <SendOutlined />, label: 'Follow-ups', tour: 'nav-followups' },
  { key: '/app/buyers', icon: <ShopOutlined />, label: 'Buyers' },
  { key: '/app/admin', icon: <SafetyCertificateOutlined />, label: 'Admin', ownerOnly: true },
];

function Shell({ data, reload }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [collapsed, setCollapsed] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const [tour, setTour] = useState(false);
  const [progress, setProgress] = useState(false);
  const first = useRef(true);

  useEffect(() => {
    if (first.current) {
      first.current = false;
      if (!localStorage.getItem('i2c-tour-done')) {
        const t = setTimeout(() => setTour(true), 700);
        return () => clearTimeout(t);
      }
      return;
    }
    setProgress(true);
    const t = setTimeout(() => setProgress(false), 450);
    window.scrollTo({ top: 0 });
    return () => clearTimeout(t);
  }, [location.pathname]);

  const closeTour = () => { setTour(false); localStorage.setItem('i2c-tour-done', '1'); };
  const navItems = NAV.filter((n) => !n.ownerOnly || data.currentUser?.is_owner);
  const selected = navItems.map((n) => n.key).filter((k) => location.pathname.startsWith(k)).sort((a, b) => b.length - a.length)[0] || '/app';
  const title = navItems.find((n) => n.key === selected)?.label || 'Invoice detail';

  const menu = (
    <Menu
      theme="dark" mode="inline" selectedKeys={[selected]}
      items={navItems.map((n) => ({
        key: n.key, icon: n.icon,
        label: <span data-tour={n.tour}>{n.label}</span>,
      }))}
      onClick={({ key }) => { navigate(key); setDrawer(false); }}
    />
  );

  return (
    <Layout className="shell">
      <Sider className="sider" width={232} collapsedWidth={72} collapsed={collapsed} trigger={null} breakpoint="lg" onBreakpoint={(b) => setCollapsed(b)}>
        <Link to="/" className="brand sider-brand">
          <span className="brand-mark">₹</span>{!collapsed && <span>Invoice-to-Cash</span>}
        </Link>
        {menu}
        <div className="sider-foot">
          <Button type="text" icon={<QuestionCircleOutlined />} onClick={() => setTour(true)}>
            {!collapsed && 'Product walkthrough'}
          </Button>
          <Button type="text" icon={<SwapOutlined />} onClick={() => setCollapsed(!collapsed)}>
            {!collapsed && 'Collapse'}
          </Button>
        </div>
      </Sider>

      <Layout>
        <Header className="topbar">
          <div className="topbar-left">
            <Button className="only-mobile" type="text" icon={<MenuOutlined />} aria-label="Open navigation" onClick={() => setDrawer(true)} />
            <div>
              <div className="topbar-title">{title}</div>
              <div className="topbar-sub">{data.organization} · {data.source === 'api' ? 'live API data' : 'demo data'}{data.currentUser?.role ? ` · ${data.currentUser.role}` : ''}</div>
            </div>
          </div>
          <Space size="middle">
            <Input className="topbar-search" prefix={<SearchOutlined />} placeholder="Search invoices, buyers…" aria-label="Search" />
            <Tooltip title="Review queue"><Button type="text" icon={<BellOutlined />} onClick={() => navigate('/app/review')} /></Tooltip>
            <Dropdown menu={{ items: [
              { key: 'tour', label: 'Product walkthrough', icon: <QuestionCircleOutlined />, onClick: () => setTour(true) },
              { key: 'out', label: 'Sign out', icon: <LogoutOutlined />, onClick: () => { auth.clear(); navigate('/login'); } },
            ] }}>
              <Avatar className="avatar">SG</Avatar>
            </Dropdown>
          </Space>
          {progress && <div className="route-progress" aria-hidden="true" />}
        </Header>

        <Content className="content">
          {data.source === 'demo' && (
            <Alert className="demo-alert" type="info" showIcon closable
              message="Demo data — Django API not connected. Sign in with the API running for live data." />
          )}
          {data.partial && (
            <Alert className="demo-alert" type="warning" showIcon closable
              message={`Some sections failed to load (${(data.warnings || []).join(', ')}) — showing live data for the rest. Refresh to retry.`} />
          )}
          <div className="page" key={location.pathname}>
            <Routes>
              <Route index element={<Dashboard data={data} />} />
              <Route path="invoices" element={<Invoices data={data} />} />
              <Route path="invoices/:id" element={<InvoiceDetail data={data} reload={reload} />} />
              <Route path="extract" element={<Extract data={data} reload={reload} />} />
              <Route path="review" element={<Review data={data} reload={reload} />} />
              <Route path="reconciliation" element={<Reconciliation data={data} reload={reload} />} />
              <Route path="followups" element={<Followups data={data} reload={reload} />} />
              <Route path="buyers" element={<Buyers data={data} />} />
              <Route path="admin" element={<Admin data={data} />} />
              <Route path="*" element={<Navigate to="/app" replace />} />
            </Routes>
          </div>
        </Content>
      </Layout>

      <Drawer className="nav-drawer" placement="left" width={264} open={drawer} onClose={() => setDrawer(false)} title="Invoice-to-Cash">
        {menu}
        <Button type="text" icon={<QuestionCircleOutlined />} onClick={() => { setDrawer(false); setTour(true); }}>
          Product walkthrough
        </Button>
      </Drawer>

      <nav className="bottom-nav" aria-label="Primary">
        {[
          ['/app', <DashboardOutlined />, 'Home'],
          ['/app/invoices', <FileTextOutlined />, 'Invoices'],
          ['/app/extract', <FileAddOutlined />, 'Add'],
          ['/app/reconciliation', <ReconciliationOutlined />, 'Match'],
          ['/app/followups', <SendOutlined />, 'Chase'],
        ].map(([path, icon, label]) => (
          <NavLink key={path} to={path} end={path === '/app'} className={({ isActive }) => (isActive ? 'on' : '')}>
            {icon}<span>{label}</span>
          </NavLink>
        ))}
      </nav>

      <Walkthrough open={tour} onClose={closeTour} />
    </Layout>
  );
}

/* ---------- pages ---------- */

const invoiceColumns = (navigate) => [
  { title: 'Invoice', dataIndex: 'invoice_number', render: (v, r) => <Button type="link" className="mono link-cell" onClick={() => navigate(`/app/invoices/${r.id}`)}>{v}</Button> },
  { title: 'Buyer', dataIndex: 'buyer_name', width: 230 },
  { title: 'Due', dataIndex: 'due_date', width: 150, render: (v, r) => <span>{v}{r.days_overdue > 0 && <em className="danger"> · {r.days_overdue}d late</em>}</span> },
  { title: 'Total', dataIndex: 'total', align: 'right', render: inr },
  { title: 'Balance', dataIndex: 'balance', align: 'right', render: (v) => <strong>{inr(v)}</strong> },
  { title: 'Status', dataIndex: 'status', render: (v) => <StatusTag value={v} /> },
];

function Dashboard({ data }) {
  useReveal();
  const navigate = useNavigate();
  const d = data.dashboard;
  const ageing = Object.entries(d.ageing || {}).map(([label, v]) => ({
    label: label === 'current' ? 'Current' : `${label} days`,
    amount: Number(v.amount), count: v.count,
    tone: label === 'current' ? 'ok' : label === '90+' || label === '61-90' ? 'bad' : 'warn',
  }));
  const overdue = data.invoices.filter((i) => i.status === 'overdue');
  return (
    <>
      <KpiStrip tour="kpis" items={[
        { label: 'Outstanding', value: inr(d.outstanding), note: `${data.invoices.filter((i) => Number(i.balance) > 0).length} open invoices` },
        { label: 'Overdue', value: inr(d.overdue), color: '#e5484d', note: `${overdue.length} invoices past due` },
        { label: 'DSO', value: d.dso_days, suffix: 'days', color: '#e8a33d', note: 'legal mandate: 45 days' },
        { label: 'Needs review', value: d.review_queue, note: 'low-confidence extractions' },
      ]} />

      <div className="split">
        <Section title="Ageing — how long money has waited" tour="ageing">
          <Bars rows={ageing} />
          <Text type="secondary">Buckets count open balance by days past due date.</Text>
        </Section>
        <Section title="Collections by month">
          <Columns rows={data.collections} />
        </Section>
      </div>

      <div className="split split-wide">
        <Section title="Overdue invoices" extra={<Button type="link" onClick={() => navigate('/app/invoices')}>All invoices</Button>}>
          <Table size="middle" rowKey="id" pagination={false} dataSource={overdue}
            columns={invoiceColumns(navigate)} scroll={{ x: 640 }}
            locale={{ emptyText: <Empty description="Nothing overdue" /> }} />
        </Section>
        <Section title="Buyer risk" tour="risk">
          <ul className="risk-list">
            {data.risks.slice(0, 5).map((r) => (
              <li key={r.buyer}>
                <div className="risk-head">
                  <span>{r.buyer}</span>
                  <span className={`risk-score ${r.level}`}>{r.score}</span>
                </div>
                <Progress percent={r.score} showInfo={false} size="small"
                  strokeColor={r.level === 'high' ? '#e5484d' : r.level === 'medium' ? '#e8a33d' : '#35b37e'} />
                <Text type="secondary">{(r.reasons || []).join(' · ')}</Text>
              </li>
            ))}
          </ul>
        </Section>
      </div>
    </>
  );
}

function Invoices({ data }) {
  useReveal();
  const navigate = useNavigate();
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const rows = data.invoices.filter((i) =>
    (filter === 'all' || i.status === filter) &&
    (`${i.invoice_number} ${i.buyer_name}`.toLowerCase().includes(query.toLowerCase())));
  return (
    <>
      <div className="page-tools reveal">
        <Segmented value={filter} onChange={setFilter} options={[
          { label: 'All', value: 'all' }, { label: 'Overdue', value: 'overdue' },
          { label: 'Issued', value: 'issued' }, { label: 'Part paid', value: 'part_paid' },
          { label: 'Paid', value: 'paid' }, { label: 'Review', value: 'review' },
        ]} />
        <Space>
          <Input prefix={<SearchOutlined />} placeholder="Invoice or buyer" value={query}
            onChange={(e) => setQuery(e.target.value)} allowClear />
          <Button type="primary" icon={<FileAddOutlined />} onClick={() => navigate('/app/extract')}>Add invoice</Button>
        </Space>
      </div>
      <Section title={`${rows.length} invoices`}>
        <Table rowKey="id" dataSource={rows} columns={invoiceColumns(navigate)}
          scroll={{ x: 720 }} pagination={{ pageSize: 10, hideOnSinglePage: true }} />
      </Section>
    </>
  );
}

function InvoiceDetail({ data, reload }) {
  const { id } = useParams();
  const navigate = useNavigate();
  const { message } = AntApp.useApp();
  const inv = data.invoices.find((i) => String(i.id) === id);
  if (!inv) return <Empty description="Invoice not found" />;
  const conf = inv.extraction?.confidence || {};
  const draft = async () => {
    if (data.source === 'api') {
      try { await actions.draftFollowup(inv.id, 1); message.success('Follow-up draft created'); reload(); }
      catch { message.error('Could not create draft'); }
    } else message.info('Demo mode — connect the API to create drafts');
    navigate('/app/followups');
  };
  return (
    <>
      <Button type="link" onClick={() => navigate('/app/invoices')}>← All invoices</Button>
      <div className="detail-head reveal in">
        <div>
          <Title level={2} className="mono">{inv.invoice_number}</Title>
          <Text type="secondary">{inv.buyer_name} · issued {inv.invoice_date} · due {inv.due_date}</Text>
        </div>
        <Space>
          <StatusTag value={inv.status} />
          <Button type="primary" icon={<SendOutlined />} onClick={draft}>Draft follow-up</Button>
        </Space>
      </div>
      <KpiStrip items={[
        { label: 'Total', value: inrFull(inv.total) },
        { label: 'Paid', value: inrFull(inv.amount_paid), color: '#35b37e' },
        { label: 'Balance', value: inrFull(inv.balance), color: Number(inv.balance) ? '#e5484d' : undefined },
        { label: 'Days overdue', value: inv.days_overdue || 0 },
      ]} />
      <div className="split">
        <Section title="Extraction confidence">
          {Object.keys(conf).length ? (
            <ul className="conf-list">
              {Object.entries(conf).map(([k, v]) => (
                <li key={k}><span>{k.replaceAll('_', ' ')}</span>
                  <Progress percent={Math.round(v * 100)} size="small" status={v < 0.8 ? 'exception' : 'active'} />
                </li>
              ))}
            </ul>
          ) : <Text type="secondary">No extraction metadata.</Text>}
        </Section>
        <Section title="Source document">
          <pre className="source-doc">{inv.source_text || 'Source text not stored for this invoice.'}</pre>
        </Section>
      </div>
    </>
  );
}

function Extract({ data, reload }) {
  const { message } = AntApp.useApp();
  const navigate = useNavigate();
  const [result, setResult] = useState(null);
  const sample = 'Shree Ganesh Polymers\nTax Invoice SGP/2026/1064\nBuyer: Pune Auto Components\nGSTIN 27AAECP4821L1Z6\nInvoice Date: 11/12/2026  Due Date: 25/01/2027\nSubtotal: Rs. 2,40,000\nCGST 9%: 21,600  SGST 9%: 21,600\nGrand Total: Rs. 2,83,200';
  const submit = async ({ text }) => {
    if (data.source === 'api') {
      try {
        const inv = await actions.extract(text);
        setResult(inv); message.success(`Extracted ${inv.invoice_number}`); reload();
      } catch { message.error('Extraction failed'); }
    } else {
      const total = text.match(/Grand Total:\s*Rs\.?\s*([\d,]+)/i)?.[1] || '0';
      const number = text.match(/SGP\/\d{4}\/\d+/)?.[0] || 'SGP/2026/1064';
      setResult({ invoice_number: number, total: total.replaceAll(',', ''), status: 'issued', extraction: { confidence: { invoice_number: .97, total: .95, buyer_name: .9 } } });
      message.info('Demo extraction — connect the API for the LangChain service');
    }
  };
  return (
    <div className="split split-wide">
      <Section title="Paste invoice text">
        <Form layout="vertical" onFinish={submit} initialValues={{ text: sample }} requiredMark={false}>
          <Form.Item name="text" rules={[{ required: true }]}>
            <Input.TextArea rows={14} className="mono" aria-label="Invoice text" />
          </Form.Item>
          <Button type="primary" htmlType="submit" icon={<ThunderboltOutlined />}>Extract with LangChain</Button>
        </Form>
      </Section>
      <Section title="Extraction result">
        {result ? (
          <>
            <Descriptions column={1} size="small" items={[
              { key: 'n', label: 'Invoice', children: <span className="mono">{result.invoice_number}</span> },
              { key: 't', label: 'Total', children: inrFull(result.total) },
              { key: 's', label: 'Status', children: <StatusTag value={result.status} /> },
            ]} />
            <ul className="conf-list">
              {Object.entries(result.extraction?.confidence || {}).map(([k, v]) => (
                <li key={k}><span>{k.replaceAll('_', ' ')}</span><Progress percent={Math.round(v * 100)} size="small" /></li>
              ))}
            </ul>
            <Button onClick={() => navigate('/app/invoices')}>View invoices</Button>
          </>
        ) : <Empty description="Run an extraction to see fields and confidence" />}
      </Section>
    </div>
  );
}

function Review({ data, reload }) {
  const { message } = AntApp.useApp();
  const rows = data.invoices.filter((i) => i.status === 'review');
  const approve = async (inv) => {
    if (data.source === 'api') {
      try { await actions.approveReview(inv.id, {}); message.success(`${inv.invoice_number} approved`); reload(); }
      catch { message.error('Approval failed'); }
    } else message.info('Demo mode — connect the API to approve');
  };
  return (
    <Section title="Low-confidence extractions awaiting a human">
      {rows.length ? rows.map((inv) => (
        <div className="review-row reveal in" key={inv.id}>
          <div>
            <div className="mono"><strong>{inv.invoice_number}</strong> · {inv.buyer_name} · {inrFull(inv.total)}</div>
            <pre className="source-doc">{inv.source_text}</pre>
            <ul className="conf-list">
              {Object.entries(inv.extraction?.confidence || {}).map(([k, v]) => (
                <li key={k}><span>{k.replaceAll('_', ' ')}</span>
                  <Progress percent={Math.round(v * 100)} size="small" status={v < 0.8 ? 'exception' : 'active'} /></li>
              ))}
            </ul>
          </div>
          <Button type="primary" icon={<CheckCircleOutlined />} onClick={() => approve(inv)}>Approve & issue</Button>
        </div>
      )) : <Empty description="Review queue is empty" />}
    </Section>
  );
}

function Reconciliation({ data, reload }) {
  const { message } = AntApp.useApp();
  const [csvOpen, setCsvOpen] = useState(false);
  const invNo = (id) => data.invoices.find((i) => i.id === id)?.invoice_number || '—';
  const confirm = async (txn) => {
    if (data.source === 'api') {
      try { await actions.confirmMatch(txn.id); message.success('Payment applied'); reload(); }
      catch { message.error('Confirm failed'); }
    } else message.info('Demo mode — connect the API to apply payments');
  };
  return (
    <>
      <div className="page-tools reveal in">
        <Text type="secondary">Bank/UPI credits matched to invoices — confirm suggested matches to apply payment.</Text>
        <Button icon={<BankOutlined />} onClick={() => setCsvOpen(true)}>Import bank CSV</Button>
      </div>
      <Section title="Bank transactions">
        <Table rowKey="id" dataSource={data.transactions} scroll={{ x: 860 }} pagination={false}
          columns={[
            { title: 'Date', dataIndex: 'txn_date' },
            { title: 'Narration', dataIndex: 'narration', ellipsis: true },
            { title: 'Reference', dataIndex: 'reference', render: (v) => <span className="mono">{v}</span> },
            { title: 'Amount', dataIndex: 'amount', align: 'right', render: inr },
            { title: 'Suggested invoice', render: (_, r) => <span className="mono">{invNo(r.matched_invoice)}</span> },
            { title: 'Confidence', dataIndex: 'match_confidence', render: (v, r) => (
              <Tooltip title={(r.match_reasons || []).join(' · ') || 'no match'}>
                <Progress percent={Math.round((v || 0) * 100)} size="small" style={{ width: 90 }} />
              </Tooltip>) },
            { title: 'Status', dataIndex: 'status', render: (v) => <StatusTag value={v} /> },
            { title: '', render: (_, r) => r.status === 'suggested' &&
              <Button size="small" type="primary" onClick={() => confirm(r)}>Confirm</Button> },
          ]} />
      </Section>
      <Modal title="Import bank transactions (CSV)" open={csvOpen} onCancel={() => setCsvOpen(false)} footer={null}>
        <Form layout="vertical" requiredMark={false} onFinish={async ({ csv }) => {
          if (data.source === 'api') {
            try { const r = await actions.importCsv(csv); message.success(`Imported ${r.imported}, ${r.suggested_matches} suggested`); reload(); }
            catch { message.error('Import failed'); }
          } else message.info('Demo mode — connect the API to import');
          setCsvOpen(false);
        }}>
          <Form.Item label="CSV with date,amount,narration,reference" name="csv" rules={[{ required: true }]}>
            <Input.TextArea rows={6} className="mono" placeholder={'date,amount,narration,reference\n2026-12-11,50000,UPI BUYER PAYMENT,UPI123'} />
          </Form.Item>
          <Button type="primary" htmlType="submit">Import & match</Button>
        </Form>
      </Modal>
    </>
  );
}

function Followups({ data, reload }) {
  const { message } = AntApp.useApp();
  const invNo = (id) => data.invoices.find((i) => i.id === id)?.invoice_number || `#${id}`;
  const approve = async (f) => {
    if (data.source === 'api') {
      try { await actions.approveFollowup(f.id); message.success('Approved — ready to send'); reload(); }
      catch { message.error('Approval failed'); }
    } else message.info('Demo mode — connect the API to approve');
  };
  return (
    <Section title="Reminder drafts — nothing sends without your approval">
      {data.followups.length ? (
        <ul className="followup-list">
          {data.followups.map((f) => (
            <li key={f.id} className="reveal in">
              <div className="followup-head">
                <div>
                  <strong>{f.subject}</strong>
                  <div><Text type="secondary"><span className="mono">{invNo(f.invoice)}</span> · escalation level {f.level}</Text></div>
                </div>
                <Space>
                  <StatusTag value={f.status} />
                  {f.status === 'draft' && <Button type="primary" size="small" onClick={() => approve(f)}>Approve</Button>}
                </Space>
              </div>
              <pre className="followup-body">{f.body}</pre>
            </li>
          ))}
        </ul>
      ) : <Empty description="No follow-up drafts" />}
    </Section>
  );
}

function Buyers({ data }) {
  const riskFor = (name) => data.risks.find((r) => r.buyer === name);
  return (
    <Section title={`${data.buyers.length} buyers`}>
      <Table rowKey="id" dataSource={data.buyers} scroll={{ x: 780 }} pagination={false}
        columns={[
          { title: 'Buyer', dataIndex: 'name', render: (v, r) => <div><strong>{v}</strong><div><Text type="secondary">{r.city}</Text></div></div> },
          { title: 'GSTIN', dataIndex: 'gstin', render: (v) => <span className="mono">{v}</span> },
          { title: 'Terms', dataIndex: 'credit_days', render: (v) => `${v} days` },
          { title: 'Contact', render: (_, r) => <div>{r.email}<div><Text type="secondary">{r.phone}</Text></div></div> },
          { title: 'Risk', render: (_, r) => {
            const risk = riskFor(r.name);
            return risk ? <span className={`risk-score ${risk.level}`}>{risk.score}</span> : '—';
          } },
          { title: 'Open balance', align: 'right', render: (_, r) => inr(
            data.invoices.filter((i) => i.buyer === r.id).reduce((s, i) => s + Number(i.balance || 0), 0)) },
        ]} />
    </Section>
  );
}


function Admin({ data }) {
  const { message } = AntApp.useApp();
  const [state, setState] = useState(null);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    if (data.source !== 'api') return;
    try {
      const [overview, members, auditLogs, system] = await Promise.all([
        adminApi.overview(), adminApi.members(), adminApi.auditLogs(), adminApi.system(),
      ]);
      setState({ overview, members, auditLogs, system });
    } catch { setError('Admin API unavailable or owner role required.'); }
  }, [data.source]);
  useEffect(() => { load(); }, [load]);

  if (!data.currentUser?.is_owner) {
    return <Section title="Admin"><Empty description="Owner role required" /></Section>;
  }
  if (data.source !== 'api') {
    return (
      <Section title="Admin">
        <Alert type="info" showIcon message="Admin panel needs the live API — sign in (not demo data) as the owner to manage members, roles and audit logs." />
      </Section>
    );
  }
  if (error) return <Section title="Admin"><Alert type="error" showIcon message={error} /></Section>;
  if (!state) return <div className="boot"><Spin size="large" tip="Loading admin…" /></div>;
  const { overview, members, auditLogs, system } = state;
  const changeRole = async (member, role) => {
    try {
      await adminApi.setRole(member.id, role);
      message.success(`${member.username} is now ${role}`);
      load();
    } catch { message.error('Role change rejected (last-owner / self-demotion guard?)'); load(); }
  };
  return (
    <>
      <KpiStrip items={[
        { label: 'Members', value: overview.members, note: Object.entries(overview.members_by_role || {}).map(([r, n]) => `${n} ${r}`).join(' · ') },
        { label: 'Invoices', value: overview.invoices, note: `${overview.review_queue} in review` },
        { label: 'Collected', value: inr(overview.collected), color: '#35b37e', note: `${overview.payments} payments` },
        { label: 'Outstanding', value: inr(overview.outstanding), note: `${overview.unmatched_transactions} unmatched credits` },
      ]} />
      {system.storage_warning && (
        <Alert className="demo-alert" type="warning" showIcon message={system.storage_warning} />
      )}
      <Section title="Members & roles">
        <Table rowKey="id" dataSource={members} scroll={{ x: 720 }} pagination={false}
          columns={[
            { title: 'User', render: (_, m) => <div><strong>{m.username}</strong>{m.is_self && <Text type="secondary"> (you)</Text>}<div><Text type="secondary">{m.email}</Text></div></div> },
            { title: 'Role', render: (_, m) => (
              <Select value={m.role} style={{ width: 150 }} disabled={m.is_self}
                onChange={(role) => changeRole(m, role)}
                options={['owner', 'accountant', 'viewer'].map((r) => ({ value: r, label: r }))} />
            ) },
            { title: 'Staff', dataIndex: 'is_staff', render: (v) => (v ? 'yes' : 'no') },
            { title: 'Active', dataIndex: 'is_active', render: (v) => (v ? 'yes' : 'no') },
            { title: 'Last login', dataIndex: 'last_login', render: (v) => (v ? new Date(v).toLocaleString('en-IN') : 'never') },
          ]} />
        <Text type="secondary">Role changes are audited. The last owner cannot be demoted and you cannot demote yourself. There are no delete actions here — financial records are never hard-deleted.</Text>
      </Section>
      <div className="split split-wide">
        <Section title="Audit log">
          <Table rowKey="id" dataSource={auditLogs} scroll={{ x: 640 }}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
            columns={[
              { title: 'When', dataIndex: 'created_at', render: (v) => new Date(v).toLocaleString('en-IN') },
              { title: 'Actor', dataIndex: 'actor' },
              { title: 'Action', dataIndex: 'action', render: (v) => <span className="mono">{v}</span> },
              { title: 'Detail', dataIndex: 'detail', ellipsis: true, render: (v) => <span className="mono">{JSON.stringify(v)}</span> },
            ]} />
        </Section>
        <Section title="System">
          <Descriptions column={1} size="small" items={[
            { key: 'db', label: 'Database', children: system.database_engine },
            { key: 'persist', label: 'Persistent storage', children: system.persistent_storage ? 'yes' : 'no — ephemeral demo disk' },
            { key: 'debug', label: 'Debug mode', children: system.debug ? 'ON (dev only)' : 'off' },
            { key: 'celery', label: 'Celery', children: system.celery_eager ? 'eager (in-process)' : 'worker/broker' },
            { key: 'redis', label: 'Redis', children: system.redis_configured ? 'configured' : 'not configured' },
            { key: 'ai', label: 'AI service', children: system.ai_service_configured ? 'configured' : 'local parser fallback' },
            { key: 'wh', label: 'Payment webhook', children: system.webhook_configured ? 'secret configured' : 'not configured (endpoint refuses traffic)' },
            { key: 'hosts', label: 'Allowed hosts', children: (system.allowed_hosts || []).join(', ') },
          ]} />
        </Section>
      </div>
    </>
  );
}

/* ---------- root ---------- */

function AppShell() {
  // Preview/demo deep link: /app?demo=1 opens labelled demo data.
  if (new URLSearchParams(window.location.search).has('demo') && !auth.token()) auth.setDemo();
  if (new URLSearchParams(window.location.search).has('notour')) localStorage.setItem('i2c-tour-done', '1');
  const [data, setData] = useState(null);
  const reload = useCallback(() => { loadWorkspace().then(setData); }, []);
  useEffect(reload, [reload]);
  if (!auth.token() && !auth.isDemo()) return <Navigate to="/login" replace />;
  if (!data) return <div className="boot"><Spin size="large" tip="Loading receivables…" /></div>;
  return <Shell data={data} reload={reload} />;
}

export default function App() {
  return (
    <ConfigProvider theme={{ algorithm: theme.darkAlgorithm, token: tokens, components: {
      Layout: { siderBg: '#0d1219', headerBg: 'rgba(11,15,20,.92)', bodyBg: '#0b0f14' },
      Menu: { darkItemBg: 'transparent', darkItemSelectedBg: 'rgba(47,111,237,.16)', darkItemSelectedColor: '#7aa5ff' },
      Table: { headerBg: '#10161f', rowHoverBg: 'rgba(47,111,237,.06)', borderColor: '#1a2331' },
    } }}>
      <AntApp>
        <Routes>
          <Route path="/" element={<Landing />} />
          <Route path="/login" element={<Login />} />
          <Route path="/app/*" element={<AppShell />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </AntApp>
    </ConfigProvider>
  );
}
