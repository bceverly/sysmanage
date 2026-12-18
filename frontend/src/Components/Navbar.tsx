// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useState, useEffect, useReducer, useRef } from "react";
import { NavLink, useNavigate, useLocation } from "react-router";
import { IoClose, IoMenu, IoChevronDown, IoSearch } from "react-icons/io5";
import * as Menubar from "@radix-ui/react-menubar";
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { IconButton } from '@mui/material';
import "./css/Navbar.css";
import "./css/MenuBar.css";
import SysManageLogo from "../assets/sysmanage-logo.svg";
import LanguageSelector from "./LanguageSelector";
import ConnectionStatusIndicator from "./ConnectionStatusIndicator";
import UserProfileDropdown from "./UserProfileDropdown";
import type { AboutServerInfo } from "./AboutDialog";
import { useFederationLicensed } from "../Services/federation";
import NotificationBell from "./NotificationBell";
import { useMenubarFits } from "./useMenubarFits";
import { useNavbarHeight } from "./useNavbarHeight";
import {
  getCachedLicense,
  onLicenseChange,
  refreshLicenseCache,
  watchLicense,
} from "../Services/license";
import { fetchUserPermissions, hasPermissionSync } from "../Services/permissions";
import { usePlugins } from "../plugins";
import { fetchServerInfo } from '../Services/serverInfo';

// --- Grouped "File-menu"-style navigation ---------------------------------
// The flat nav grew to ~20 destinations and got unwieldy, so the left nav is
// now a Radix menubar: non-navigating top-level CATEGORIES whose dropdown items
// are the real destinations.  Categories auto-hide when the user is licensed for
// none of their children.  On mobile the same categories render as grouped
// sections inside the slide-in drawer.
const CATEGORY_ORDER = [
  'fleet',
  'patching',
  'security',
  'automation',
  'insights',
  'admin',
] as const;
type CategoryId = (typeof CATEGORY_ORDER)[number];

const CATEGORY_META: Record<CategoryId, { key: string; def: string }> = {
  fleet: { key: 'nav.cat.fleet', def: 'Fleet' },
  patching: { key: 'nav.cat.patching', def: 'Patching' },
  security: { key: 'nav.cat.security', def: 'Security' },
  automation: { key: 'nav.cat.automation', def: 'Automation' },
  insights: { key: 'nav.cat.insights', def: 'Insights' },
  admin: { key: 'nav.cat.admin', def: 'Administration' },
};

// Map a nav path to its category.  Unmapped (e.g. a new Pro+ plugin) paths fall
// back to "insights" so nothing silently disappears from the bar.
const PATH_CATEGORY: Record<string, CategoryId> = {
  '/hosts': 'fleet',
  '/map': 'fleet',
  '/sites': 'fleet',
  '/hardware-health': 'fleet',
  '/backups': 'fleet',
  '/tenants': 'fleet',
  '/provisioning': 'fleet',
  '/airgap/repositories': 'fleet',
  '/airgap/collections': 'fleet',
  '/updates': 'patching',
  '/advisories': 'patching',
  '/os-lifecycle': 'patching',
  '/os-upgrades': 'patching',
  '/maintenance-windows': 'patching',
  '/content': 'patching',
  '/vulnerabilities': 'security',
  '/compliance': 'security',
  '/fips-compliance': 'security',
  '/alerts': 'security',
  '/malware': 'security',
  '/time-sync': 'security',
  '/secrets': 'security',
  '/gpg-keys': 'security',
  '/scripts': 'automation',
  '/config-profiles': 'automation',
  '/config-drift': 'automation',
  '/config-jobs': 'automation',
  '/query-packs': 'automation',
  '/custom-metrics': 'automation',
  '/advisor': 'insights',
  '/host-metrics': 'insights',
  '/asset-discovery': 'insights',
  '/reports': 'insights',
  '/reports/audit-log': 'security',
  '/audit-analytics': 'insights',
  '/secrets-analytics': 'insights',
  '/container-analytics': 'insights',
  '/health': 'insights',
  '/users': 'admin',
  '/settings': 'admin',
};

// Nav destinations that require a specific security ROLE to be usable. A user
// who lacks the role has the item hidden outright -- a menu entry that would
// only 403 on click should never be shown. Keyed path -> role name (the backend
// SecurityRoles value returned by /api/v1/user/permissions). A Map keeps the
// dynamic lookup clear of the detect-object-injection lint rule.
const PATH_PERMISSION = new Map<string, string>([
  ['/custom-metrics', 'Manage Custom Metrics'],
  ['/host-metrics', 'View Host Details'],
  ['/asset-discovery', 'View Host Details'],
  ['/malware', 'View Host Details'],
  ['/time-sync', 'View Host Details'],
  ['/hardware-health', 'View Host Details'],
  ['/backups', 'View Host Details'],
  ['/reports/audit-log', 'View Audit Log'],
  ['/airgap/repositories', 'View Air-Gap'],
  ['/airgap/collections', 'View Air-Gap'],
]);

interface NavLeaf {
  path: string;
  label: string;
}

interface NavCategory {
  id: CategoryId;
  label: string;
  items: NavLeaf[];
}

// Build the visible, RBAC-filtered, grouped nav categories from the current
// license / server-role inputs.  Extracted from <Navbar/> as a pure function to
// keep the component's cognitive complexity down; it owns all the per-
// destination gating conditionals.  Exported for unit testing.
export function buildNavCategories(
  t: TFunction,
  opts: {
    navItems: { path: string; labelKey: string; featureFlag?: string }[];
    activeLicenseFeatures: string[];
    activeLicenseModules: string[];
    federationLicensed: boolean;
    serverRole: string;
  },
): NavCategory[] {
  const {
    navItems,
    activeLicenseFeatures,
    activeLicenseModules,
    federationLicensed,
    serverRole,
  } = opts;

  // Paths hardcoded here -- plugins must not duplicate these.
  const hardcodedPaths = new Set(['/', '/hosts', '/users', '/updates', '/os-upgrades', '/maintenance-windows', '/secrets', '/scripts', '/config-profiles', '/config-drift', '/config-jobs', '/query-packs', '/advisor', '/asset-discovery', '/malware', '/time-sync', '/hardware-health', '/backups', '/reports', '/reports/audit-log', '/airgap/repositories', '/airgap/collections']);
  const hardcodedLabels = new Set([
    t('nav.secrets'),
    t('nav.scripts'),
    t('nav.reports'),
  ]);

  // Plugin nav items, gated by feature flag and de-duplicated vs. hardcoded nav.
  const visiblePluginNavItems = navItems.filter(item => {
    if (hardcodedPaths.has(item.path)) return false;
    if (hardcodedLabels.has(t(item.labelKey))) return false;
    if (!item.featureFlag) return true;
    return activeLicenseFeatures.includes(item.featureFlag);
  });

  // Build the visible leaf destinations (hardcoded + plugin), each already
  // gated, then group them into ordered categories.
  const leaves: NavLeaf[] = [];
  const pushIf = (cond: boolean, path: string, label: string) => {
    if (cond) leaves.push({ path, label });
  };
  pushIf(true, '/hosts', t('nav.hosts'));
  pushIf(true, '/map', t('nav.map'));
  pushIf(federationLicensed, '/sites', t('nav.sites'));
  pushIf(true, '/updates', t('nav.updates'));
  pushIf(true, '/os-upgrades', t('nav.osUpgrades'));
  pushIf(true, '/maintenance-windows', t('nav.maintenanceWindows'));
  pushIf(
    activeLicenseModules.includes('secrets_engine'),
    '/secrets',
    t('nav.secrets'),
  );
  pushIf(true, '/scripts', t('nav.scripts'));
  pushIf(
    activeLicenseModules.includes('config_management_engine'),
    '/config-profiles',
    t('nav.configProfiles', 'Config Profiles'),
  );
  pushIf(
    activeLicenseModules.includes('config_management_engine'),
    '/config-drift',
    t('nav.configDrift', 'Config Drift'),
  );
  pushIf(
    activeLicenseModules.includes('config_management_engine'),
    '/config-jobs',
    t('nav.configJobs', 'Fleet Jobs'),
  );
  pushIf(
    activeLicenseModules.includes('query_pack_engine'),
    '/query-packs',
    t('nav.queryPacks', 'Query Packs'),
  );
  pushIf(
    activeLicenseModules.includes('advisor_engine'),
    '/advisor',
    t('nav.advisor', 'Advisor'),
  );
  pushIf(
    activeLicenseModules.includes('asset_discovery_engine'),
    '/asset-discovery',
    t('nav.assetDiscovery', 'Network Discovery'),
  );
  pushIf(
    activeLicenseModules.includes('malware_engine'),
    '/malware',
    t('nav.malware', 'Malware'),
  );
  // Phase 23.3: OSS -- every clock, measured by the server.
  pushIf(true, '/time-sync', t('nav.timeSync', 'Time Sync'));
  // Phase 23.1: OSS -- drives, arrays, pools and sensors, fleet-wide.
  pushIf(true, '/hardware-health', t('nav.hardwareHealth', 'Hardware Health'));
  // Phase 24: OSS -- fleet backup with restate.
  pushIf(true, '/backups', t('nav.backups', 'Backups'));
  pushIf(
    activeLicenseModules.includes('reporting_engine') &&
      activeLicenseFeatures.includes('reports'),
    '/reports',
    t('nav.reports'),
  );
  // The audit log is Community: without this the only way in was the Reports
  // page, which needs the Professional reporting engine, so a Community
  // install had no menu entry for its own audit log (2026-11-05).
  pushIf(true, '/reports/audit-log', t('reports.auditLog', 'Audit Log'));
  pushIf(
    serverRole === 'repository' &&
      activeLicenseModules.includes('airgap_repository_engine'),
    '/airgap/repositories',
    t('nav.airgapRepositories', 'Air-Gap Repos'),
  );
  pushIf(
    serverRole === 'collector' &&
      activeLicenseModules.includes('airgap_collector_engine'),
    '/airgap/collections',
    t('nav.airgapCollections', 'Air-Gap Collections'),
  );
  pushIf(true, '/users', t('nav.users'));
  pushIf(true, '/settings', t('nav.settings', 'Settings'));
  for (const item of visiblePluginNavItems) {
    leaves.push({ path: item.path, label: t(item.labelKey) });
  }

  const grouped: Record<CategoryId, NavLeaf[]> = {
    fleet: [], patching: [], security: [], automation: [], insights: [], admin: [],
  };
  // RBAC nav: drop destinations the user lacks the required security role for,
  // so an unusable item is hidden entirely rather than shown then 403'd.
  const accessibleLeaves = leaves.filter(leaf => {
    const requiredRole = PATH_PERMISSION.get(leaf.path);
    return !requiredRole || hasPermissionSync(requiredRole);
  });
  for (const leaf of accessibleLeaves) {
    grouped[PATH_CATEGORY[leaf.path] ?? 'insights'].push(leaf);
  }
  return CATEGORY_ORDER
    .map(id => ({
      id,
      label: t(CATEGORY_META[id].key, CATEGORY_META[id].def),
      items: grouped[id],
    }))
    .filter(c => c.items.length > 0);
}

const Navbar = () => {
  const [showMenu, setShowMenu] = useState(false);
  const { t, i18n } = useTranslation();
  // Measured: the menubar shows only while it fits beside the logo and the
  // toolbar; otherwise the compact menu button and drawer take over.
  const navRef = useRef<HTMLElement>(null);
  const headerRef = useNavbarHeight();
  const logoRef = useRef<HTMLAnchorElement>(null);
  const menubarRef = useRef<HTMLDivElement>(null);
  const toolbarRef = useRef<HTMLDivElement>(null);
  // Phase 12.3: hide the Sites link entirely when the federation
  // controller engine isn't loaded.  The Sites page itself remains
  // reachable by direct URL (where it shows the Enterprise upsell),
  // but it's not surfaced via the nav for OSS / unlicensed users.
  const { licensed: federationLicensed } = useFederationLicensed();
  const navigate = useNavigate();
  const location = useLocation();
  const { navItems, navbarWidgets } = usePlugins();
  const [activeLicenseFeatures, setActiveLicenseFeatures] = useState<string[]>([]);
  const [activeLicenseModules, setActiveLicenseModules] = useState<string[]>([]);
  // Bumped once the caller's security-role permissions load, to re-render the
  // nav with any role-gated destinations now resolvable.  useReducer (rather
  // than a useState counter whose value is never read) is the idiomatic
  // force-update.
  const [, bumpPermissionsVersion] = useReducer((n: number) => n + 1, 0);
  // Phase 11 -- server role chip ("Collector" / "Repository").  Hidden on
  // ``standard`` deployments so the OSS UI stays uncluttered.
  const [serverRole, setServerRole] = useState<string>("standard");
  // The whole server-info response, for the user menu's About dialog.
  const [serverInfo, setServerInfo] = useState<AboutServerInfo | null>(null);
  const [roleEngineLoaded, setRoleEngineLoaded] = useState<boolean>(true);
  // Phase 12 -- federation role chip ("Coordinator" / "Site").  Independent
  // axis from the air-gap role above; hidden when federation_role is "none".
  const [federationRole, setFederationRole] = useState<string>("none");
  const [federationEngineLoaded, setFederationEngineLoaded] =
    useState<boolean>(true);

  // Refresh the license cache (shared with HostDetail / Hosts / Settings via
  // ``getCachedLicense``) and mirror it into local state -- on EVERY cache
  // change, not just the first fetch: a fetch that failed while the server
  // was restarting is retried by the cache, and the menu must follow it.
  useEffect(() => {
    const mirror = () => {
      const licenseInfo = getCachedLicense();
      setActiveLicenseFeatures(licenseInfo?.active ? (licenseInfo.features ?? []) : []);
      setActiveLicenseModules(licenseInfo?.active ? (licenseInfo.modules ?? []) : []);
    };
    const unsubscribe = onLicenseChange(mirror);
    mirror(); // whatever is already known (e.g. from a previous page)
    if (localStorage.getItem('bearer_token')) {
      watchLicense();
      void refreshLicenseCache().then(mirror);
    }
    return () => { unsubscribe(); };
  }, []);

  // Load the caller's security-role permissions so the nav can HIDE
  // destinations they can't use (RBAC nav). ``hasPermissionSync`` reads the
  // module-scope cache this populates; bump local state so the nav re-renders
  // once permissions land. Only when authenticated -- no perms pre-login.
  useEffect(() => {
    if (!localStorage.getItem('bearer_token')) return;
    let cancelled = false;
    fetchUserPermissions()
      .then(() => { if (!cancelled) bumpPermissionsVersion(); })
      .catch(() => { /* leave role-gated items hidden if perms can't load */ });
    return () => { cancelled = true; };
  }, []);

  // Phase 11 -- fetch the server-info once on mount so we can render the
  // role chip.  Only fetch when authenticated: the air-gap role is
  // operator-facing detail that must not leak to a pre-login visitor.
  useEffect(() => {
    if (!localStorage.getItem('bearer_token')) return;
    let cancelled = false;
    fetchServerInfo()
      .then(r => (r.ok ? r.json() : null))
      .then(info => {
        if (cancelled || !info) return;
        setServerInfo(info);
        setServerRole(info.role || 'standard');
        setRoleEngineLoaded(Boolean(info.role_engine_loaded));
        setFederationRole(info.federation_role || 'none');
        setFederationEngineLoaded(Boolean(info.federation_engine_loaded));
      })
      .catch(() => {
        // Endpoint may not be reachable yet during cold-start; default
        // to standard so we don't render a stale chip.
      });
    return () => { cancelled = true; };
  }, []);

  const toggleMenu = () => setShowMenu(v => !v);
  const closeMenuOnMobile = () => {
    if (window.innerWidth <= 1150) setShowMenu(false);
  };

  const menuVisible = localStorage.getItem('bearer_token') ? 'visible' : 'hidden';

  const categories = buildNavCategories(t, {
    navItems,
    activeLicenseFeatures,
    activeLicenseModules,
    federationLicensed,
    serverRole,
  });
  const menubarFits = useMenubarFits(
    { nav: navRef, logo: logoRef, menubar: menubarRef, toolbar: toolbarRef },
    [i18n.language, categories.length, serverRole, federationRole],
  );

  const isItemActive = (path: string) =>
    location.pathname === path || location.pathname.startsWith(path + '/');
  const isCategoryActive = (items: NavLeaf[]) =>
    items.some(i => isItemActive(i.path));

  // Phase 11 role chip -- only renders when this is half of an air-gap pair.
  const roleLabelFallback =
    serverRole === 'collector' ? 'Air-Gap Collector' : 'Air-Gapped Repository';
  const roleLabelText = t(`nav.role.${serverRole}`, roleLabelFallback);
  const tooltipText = roleEngineLoaded
    ? roleLabelText
    : t('nav.role.engineMissing', 'Required Pro+ engine not loaded; check license.');
  const roleChip = (serverRole === 'standard' || menuVisible !== 'visible') ? null : (
    <span
      className={`nav__role-chip nav__role-chip--${serverRole}` +
        (roleEngineLoaded ? '' : ' nav__role-chip--degraded')}
      title={tooltipText}
    >
      {roleLabelText}
    </span>
  );

  // Phase 12 federation chip -- independent of the air-gap chip above.
  const federationLabelFallback =
    federationRole === 'coordinator' ? 'Federation Coordinator' : 'Federation Site';
  const federationLabelText = t(`nav.federationRole.${federationRole}`, federationLabelFallback);
  const federationTooltip = federationEngineLoaded
    ? federationLabelText
    : t('nav.federationRole.engineMissing', 'Required Pro+ federation engine not loaded; check license.');
  const federationChip = (federationRole === 'none' || menuVisible !== 'visible') ? null : (
    <span
      className={`nav__role-chip nav__federation-chip nav__federation-chip--${federationRole}` +
        (federationEngineLoaded ? '' : ' nav__role-chip--degraded')}
      title={federationTooltip}
    >
      {federationLabelText}
    </span>
  );

  // Render nothing at all on the pre-auth screens (login / reset-password /
  // accept-invitation) OR whenever there's no session, so the app-shell bar
  // (logo + menubar) never appears over the login form. The route check is the
  // authoritative one: a stale bearer_token can linger in localStorage on
  // /login, so gating on the token alone would still leak the bar. All hooks
  // above run unconditionally, so this early return is safe.
  const preAuthPaths = ['/login', '/login/sso', '/reset-password', '/accept-invitation'];
  if (preAuthPaths.includes(location.pathname) || menuVisible !== 'visible') {
    return null;
  }

  return (
    <header ref={headerRef} className="header">
      <nav ref={navRef} className={`nav container${menubarFits ? '' : ' nav--compact'}`}>
        <NavLink ref={logoRef} to="/" className="nav__logo" title={t('nav.dashboard', 'Dashboard')}>
          <img src={SysManageLogo} alt={t('nav.logoAlt', 'SysManage')} className="nav__logo-img" />
          {roleChip}
          {federationChip}
        </NavLink>

        {menuVisible === 'visible' && (
          <>
            {/* Desktop: grouped Radix menubar (categories don't navigate). */}
            <Menubar.Root ref={menubarRef} className="nav__menubar">
              {categories.map(cat => (
                <Menubar.Menu key={cat.id}>
                  <Menubar.Trigger
                    className={
                      'menubar__trigger' +
                      (isCategoryActive(cat.items) ? ' menubar__trigger--active' : '')
                    }
                  >
                    {cat.label}
                    <IoChevronDown className="menubar__caret" aria-hidden="true" />
                  </Menubar.Trigger>
                  <Menubar.Portal>
                    <Menubar.Content
                      className="menubar__content"
                      align="start"
                      sideOffset={8}
                    >
                      {cat.items.map(item => (
                        <Menubar.Item
                          key={item.path}
                          className={
                            'menubar__item' +
                            (isItemActive(item.path) ? ' menubar__item--active' : '')
                          }
                          onSelect={() => navigate(item.path)}
                        >
                          {item.label}
                        </Menubar.Item>
                      ))}
                    </Menubar.Content>
                  </Menubar.Portal>
                </Menubar.Menu>
              ))}
            </Menubar.Root>

            {/* Mobile: same categories as grouped sections in a slide-in drawer. */}
            <div
              className={`nav__drawer ${showMenu ? 'show-menu' : ''}`}
              id="nav-menu"
            >
              <ul className="nav__mobile-list">
                {categories.map(cat => (
                  <li key={cat.id} className="nav__mobile-group">
                    <span className="nav__mobile-group-title">{cat.label}</span>
                    {cat.items.map(item => (
                      <NavLink
                        key={item.path}
                        to={item.path}
                        className="nav__link nav__mobile-link"
                        onClick={closeMenuOnMobile}
                      >
                        {item.label}
                      </NavLink>
                    ))}
                  </li>
                ))}
              </ul>
              <button
                className="nav__close"
                id="nav-close"
                onClick={toggleMenu}
                aria-label={t('nav.closeMenu', 'Close menu')}
                type="button"
              >
                <IoClose />
              </button>
            </div>
          </>
        )}

        {/* Utility toolbar -- language, connection, notifications, account. */}
        {menuVisible === "visible" && (
          <div ref={toolbarRef} className="nav__language-toolbar">
            {navbarWidgets
              .filter((w) => {
                if (w.moduleRequired && !activeLicenseModules.includes(w.moduleRequired)) return false;
                if (w.featureFlag && !activeLicenseFeatures.includes(w.featureFlag)) return false;
                return true;
              })
              .map((w) => {
                const Widget = w.component;
                return <Widget key={w.id} />;
              })}
            <IconButton
              onClick={() => globalThis.dispatchEvent(new globalThis.Event('open-command-palette'))}
              size="small"
              title={t('nav.search', 'Search (Ctrl+K)')}
              aria-label={t('nav.search', 'Search (Ctrl+K)')}
              sx={{ color: 'inherit', mr: 0.5 }}
            >
              <IoSearch />
            </IconButton>
            <ConnectionStatusIndicator />
            <NotificationBell />
            <UserProfileDropdown serverInfo={serverInfo} />
            <LanguageSelector />
          </div>
        )}

        {menuVisible === "visible" && (
          <button
            className="nav__toggle"
            id="nav-toggle"
            onClick={toggleMenu}
            aria-label={t('nav.toggleMenu', 'Toggle menu')}
            type="button"
          >
            <IoMenu />
          </button>
        )}
      </nav>
    </header>
  );
};

export default Navbar;
