// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useState, useMemo, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import api from '../Services/api';
import { hasPermission, SecurityRoles } from '../Services/permissions';
import FederationReportPanel from '../Components/FederationReportPanel';
import { refreshLicenseCache, isModuleLicensed } from '../Services/license';

import {
  Box,
  Typography,
  Card,
  CardContent,
  CardMedia,
  TextField,
  InputAdornment,
  Select,
  MenuItem,
  FormControl,
  InputLabel,
  Grid,
  Tabs,
  Tab,
  Chip,
  Button,
} from '@mui/material';
import {
  Search as SearchIcon,
  Assessment as ReportIcon,
  GetApp as DownloadIcon,
  Visibility as ViewIcon,
} from '@mui/icons-material';

interface TabPanelProps {
  readonly children?: React.ReactNode;
  readonly index: number;
  readonly value: number;
}

function TabPanel(props: TabPanelProps) {
  const { children, value, index, ...other } = props;

  return (
    <div
      role="tabpanel"
      hidden={value !== index}
      id={`reports-tabpanel-${index}`}
      aria-labelledby={`reports-tab-${index}`}
      {...other}
    >
      {value === index && <Box sx={{ p: 3 }}>{children}</Box>}
    </div>
  );
}

interface ReportCardData {
  id: string;
  name: string;
  description: string;
  category: 'hosts' | 'users' | 'security';
  screenshot: string;
  tags: string[];
}

interface ReportCardComponentProps {
  report: ReportCardData;
  onView: (reportId: string) => void;
  onGenerate: (reportId: string) => void;
  canViewReport: boolean;
  canGeneratePdfReport: boolean;
}

const ReportCard: React.FC<ReportCardComponentProps> = ({
  report,
  onView,
  onGenerate,
  canViewReport,
  canGeneratePdfReport,
}) => {
  const { t } = useTranslation();

  return (
    <Grid size={{ xs: 12, sm: 6, md: 4, lg: 3 }}>
      <Card
        sx={{
          height: '100%',
          display: 'flex',
          flexDirection: 'column',
          transition: 'transform 0.2s, box-shadow 0.2s',
          '&:hover': {
            transform: 'translateY(-4px)',
            boxShadow: 4,
          }
        }}
      >
        <CardMedia
          component="img"
          height="200"
          image={report.screenshot}
          alt={report.name}
          sx={{
            objectFit: 'cover',
            backgroundColor: 'rgba(0,0,0,0.1)',
            border: '1px solid rgba(255,255,255,0.1)'
          }}
          onError={(e) => {
            // Fallback to placeholder if screenshot doesn't exist
            (e.target as HTMLImageElement).src = 'data:image/svg+xml;base64,PHN2ZyB3aWR0aD0iMzAwIiBoZWlnaHQ9IjIwMCIgdmlld0JveD0iMCAwIDMwMCAyMDAiIGZpbGw9Im5vbmUiIHhtbG5zPSJodHRwOi8vd3d3LnczLm9yZy8yMDAwL3N2ZyI+CjxyZWN0IHdpZHRoPSIzMDAiIGhlaWdodD0iMjAwIiBmaWxsPSIjMzc0MTUxIi8+CjxyZWN0IHg9IjIwIiB5PSIyMCIgd2lkdGg9IjI2MCIgaGVpZ2h0PSIxNjAiIGZpbGw9IiM0QTU1NjgiLz4KPHN2ZyB4PSI5NSIgeT0iNjAiIHdpZHRoPSIxMTAiIGhlaWdodD0iODAiIGZpbGw9IiM2Qjc0ODQiPgo8cGF0aCBkPSJNMTAgMTBINTBWNDBIMTBWMTBaIi8+CjxwYXRoIGQ9Ik02MCAyMEgxMDBWNDBINjBWMjBaIi8+CjxwYXRoIGQ9Ik0xMCA2MEg3MFY3MEgxMFY2MFoiLz4KPHN2ZyB4PSIxMzAiIHk9IjEyMCIgd2lkdGg9IjQwIiBoZWlnaHQ9IjQwIiBmaWxsPSIjOUNBM0FGIIB2aWV3Qm94PSIwIDAgMjQgMjQiPgo8cGF0aCBkPSJNMTQgMlY2SDE2TDE0IDhMMTEgNUwxNCAyWk02IDJWMjBMMTggMjBWOEwxMiAySDZaTTggNEgxMFY2SDhWNFpNOCA4SDEwVjEwSDhWOFpNOCAxMkgxNlYxNEg4VjEyWk04IDE2SDE2VjE4SDhWMTZaIi8+Cjwvc3ZnPgo8L3N2Zz4=';
          }}
        />
        <CardContent sx={{ flexGrow: 1, display: 'flex', flexDirection: 'column' }}>
          <Typography gutterBottom variant="h6" component="div" sx={{ fontWeight: 600 }}>
            {report.name}
          </Typography>
          <Typography
            variant="body2"
            sx={{
              color: "text.secondary",
              flexGrow: 1,
              mb: 2,
              overflow: 'hidden',
              display: '-webkit-box',
              WebkitLineClamp: 3,
              WebkitBoxOrient: 'vertical'
            }}>
            {report.description}
          </Typography>
          <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
            {report.tags.map((tag) => (
              <Chip
                key={tag}
                label={tag}
                size="small"
                variant="outlined"
                sx={{ fontSize: '0.7rem' }}
              />
            ))}
          </Box>
        </CardContent>
        <Box sx={{ p: 2, pt: 0, display: 'flex', gap: 1 }}>
          {canViewReport && (
            <Button
              variant="outlined"
              startIcon={<ViewIcon />}
              fullWidth
              size="small"
              onClick={() => onView(report.id)}
            >
              {t('reports.viewReport', 'View Report')}
            </Button>
          )}
          {canGeneratePdfReport && (
            <Button
              variant="contained"
              startIcon={<DownloadIcon />}
              fullWidth
              size="small"
              onClick={() => onGenerate(report.id)}
            >
              {t('reports.generatePdf', 'Generate PDF')}
            </Button>
          )}
        </Box>
      </Card>
    </Grid>
  );
};

const Reports: React.FC = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();

  // Federation is an ENTERPRISE feature (features.py: FEDERATION_* live in the
  // Enterprise tier, owned by federation_controller_engine). The Federation
  // reports tab must NOT show to a Professional/Community user -- we shouldn't
  // surface a feature they aren't licensed for. Gate on that engine being
  // licensed; default hidden until the license cache resolves.
  const [federationLicensed, setFederationLicensed] = useState(false);
  // The Automatic Updates report is the Enterprise automation_engine's (26.7):
  // reporting is Professional, so a Professional user must not be offered it.
  const [automationLicensed, setAutomationLicensed] = useState(false);
  useEffect(() => {
    let canceled = false;
    refreshLicenseCache()
      .then(() => {
        if (!canceled) {
          setFederationLicensed(isModuleLicensed('federation_controller_engine'));
          setAutomationLicensed(isModuleLicensed('automation_engine'));
        }
      })
      .catch(() => {
        if (!canceled) {
          setFederationLicensed(false);
          setAutomationLicensed(false);
        }
      });
    return () => { canceled = true; };
  }, []);

  // Tab names for URL hash -- federation only present when licensed, so its
  // hash/index stay consistent with what's actually rendered.
  const tabNames = useMemo(
    () => ['hosts', 'users', 'security', ...(federationLicensed ? ['federation'] : [])],
    [federationLicensed],
  );

  // Initialize tab from URL hash
  const getInitialTab = () => {
    const hash = globalThis.location.hash.slice(1);
    const tabIndex = tabNames.indexOf(hash);
    return Math.max(tabIndex, 0);
  };

  const [tabValue, setTabValue] = useState(getInitialTab);

  // Handle tab change and update URL hash
  const handleTabChange = (_event: React.SyntheticEvent, newValue: number) => {
    setTabValue(newValue);
    setSearchTerm(''); // Clear search when switching tabs
    // Safely access array element with bounds check
    if (newValue >= 0 && newValue < tabNames.length) {
      globalThis.location.hash = tabNames[newValue]; // nosemgrep: detect-object-injection
    }
  };

  // Listen for hash changes (browser back/forward)
  useEffect(() => {
    const handleHashChange = () => {
      const hash = globalThis.location.hash.slice(1);
      const tabIndex = tabNames.indexOf(hash);
      if (tabIndex >= 0) {
        setTabValue(tabIndex);
      }
    };

    globalThis.addEventListener('hashchange', handleHashChange);
    return () => globalThis.removeEventListener('hashchange', handleHashChange);
  }, [tabNames]);
  const [searchTerm, setSearchTerm] = useState('');
  const [searchField, setSearchField] = useState<'name' | 'description'>('name');

  // Permission states
  const [canViewReport, setCanViewReport] = useState<boolean>(false);
  const [canGeneratePdfReport, setCanGeneratePdfReport] = useState<boolean>(false);
  const [canViewAuditLog, setCanViewAuditLog] = useState<boolean>(false);

  // Check permissions
  useEffect(() => {
    const checkPermissions = async () => {
      const [viewReport, generatePdf, viewAuditLog] = await Promise.all([
        hasPermission(SecurityRoles.VIEW_REPORT),
        hasPermission(SecurityRoles.GENERATE_PDF_REPORT),
        hasPermission(SecurityRoles.VIEW_AUDIT_LOG)
      ]);
      setCanViewReport(viewReport);
      setCanGeneratePdfReport(generatePdf);
      setCanViewAuditLog(viewAuditLog);
    };
    // Fail CLOSED and say so.  Unguarded, an expired session or a network
    // blip rejected here into an UNHANDLED promise: the permission flags
    // stayed false, the buttons stayed disabled, and nothing on screen
    // explained why.  See ROADMAP Phase 19 -- 16 call sites had this shape.
    checkPermissions().catch((error: unknown) => {
      console.error('Failed to resolve permissions:', error);
    });
  }, []);

  const filteredReports = useMemo(() => {
    // Screenshots are fetched relative to the page, like every other API
    // call (the axios client's baseURL is ''): the Vite proxy forwards /api
    // in development and nginx does in production.  A hard-coded
    // http://<host>:8080 bypassed both -- it failed behind nginx, where 8080
    // is not public, and pointed a WebUI on another port at whatever server
    // held 8080 instead of its own.
    const baseURL = '';

    // Mock data for reports - in real implementation, this would come from API
    const availableReports: ReportCardData[] = [
      {
        id: 'registered-hosts',
        name: t('reports.registeredHosts.name', 'Registered Hosts'),
        description: t('reports.registeredHosts.description', 'Complete listing of all registered hosts showing basic information and operating system details including hostname, IP addresses, OS version, and status.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/registered-hosts.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.systemInfo', 'system info'), t('reports.tag.basic', 'basic')]
      },
      {
        id: 'hosts-with-tags',
        name: t('reports.hostsWithTags.name', 'Hosts with Tags'),
        description: t('reports.hostsWithTags.description', 'Shows all registered hosts along with their assigned tags for easy categorization and filtering. Useful for organizing hosts by environment, purpose, or department.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/hosts-with-tags.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.tags', 'tags'), t('reports.tag.organization', 'organization')]
      },
      {
        id: 'untagged-machines',
        name: t('reports.untaggedMachines.name', 'Untagged Machines'),
        description: t('reports.untaggedMachines.description', 'Machines that have no asset tag yet, with every operating system installed on each one, its vendor, model, serial number, and system UUID. Use it to find hardware that still needs a label.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/untagged-machines.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.assetTags', 'asset tags'), t('reports.tag.hardware', 'hardware')]
      },
      {
        id: 'backup-sla',
        name: t('reports.backupSla.name', 'Backup SLA'),
        description: t('reports.backupSla.description', 'For every backed-up host: whether its recovery point objective (twice its backup interval) is met now and on each of the last 30 days, its failed backups, its last full-read verification, and its repository size.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/backup-sla.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.backups', 'backups'), t('reports.tag.compliance', 'compliance')]
      },
      {
        id: 'automatic-updates',
        name: t('reports.automaticUpdates.name', 'Automatic Updates'),
        description: t('reports.automaticUpdates.description', 'For each automatic update policy and fleet over the last 30 days: runs, hosts patched, failed runs, reboots, and the median time from a patch for a critical CVE appearing on a host to its being applied there.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/automatic-updates.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.updates', 'updates'), t('reports.tag.compliance', 'compliance')]
      },
      {
        id: 'users-list',
        name: t('reports.usersList.name', 'SysManage Users'),
        description: t('reports.usersList.description', 'Comprehensive list of all SysManage users showing their profiles, roles, permissions, and account status. Includes user creation dates and last login times.'),
        category: 'users',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/users-list.png`,
        tags: [t('reports.tag.users', 'users'), t('reports.tag.accounts', 'accounts'), t('reports.tag.permissions', 'permissions')]
      },
      {
        id: 'user-rbac',
        name: t('reports.userRbac.name', 'User Security Roles (RBAC)'),
        description: t('reports.userRbac.description', 'Complete view of all users with their assigned security roles organized by role groups. Shows the granular permission structure for role-based access control across the system.'),
        category: 'security',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/user-rbac.png`,
        tags: [t('reports.tag.users', 'users'), t('reports.tag.security', 'security'), t('reports.tag.rbac', 'rbac'), t('reports.tag.permissions', 'permissions'), t('reports.tag.roles', 'roles')]
      },
      {
        id: 'firewall-status',
        name: t('reports.firewallStatus.name', 'Host Firewall Status'),
        description: t('reports.firewallStatus.description', 'Detailed firewall status for all managed hosts including firewall software, enabled/disabled status, open IPv4 and IPv6 ports, and operating system information.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/firewall-status.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.security', 'security'), t('reports.tag.firewall', 'firewall'), t('reports.tag.network', 'network')]
      },
      {
        id: 'antivirus-opensource',
        name: t('reports.antivirusOpensource.name', 'Open-Source Antivirus Status'),
        description: t('reports.antivirusOpensource.description', 'Status of open-source antivirus software across all hosts showing software name, version, installation path, and enabled/disabled status.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/antivirus-opensource.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.security', 'security'), t('reports.tag.antivirus', 'antivirus'), t('reports.tag.opensource', 'opensource')]
      },
      {
        id: 'antivirus-commercial',
        name: t('reports.antivirusCommercial.name', 'Commercial Antivirus Status'),
        description: t('reports.antivirusCommercial.description', 'Commercial antivirus protection status including product name, version, signature version, real-time protection status, and service status across all managed hosts.'),
        category: 'hosts',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/antivirus-commercial.png`,
        tags: [t('reports.tag.hosts', 'hosts'), t('reports.tag.security', 'security'), t('reports.tag.antivirus', 'antivirus'), t('reports.tag.commercial', 'commercial')]
      },
      {
        id: 'audit-log',
        name: t('reports.auditLogReport.name', 'Audit Log'),
        description: t('reports.auditLogReport.description', 'Complete audit trail of all user actions and system changes for compliance and security monitoring. Tracks database modifications, agent messages, and administrative operations.'),
        category: 'security',
        screenshot: `${baseURL}/api/v1/reporting/screenshots/audit-log.png`,
        tags: [t('reports.tag.users', 'users'), t('reports.tag.security', 'security'), t('reports.tag.audit', 'audit'), t('reports.tag.compliance', 'compliance'), t('reports.tag.tracking', 'tracking')]
      }
    ];

    // Determine category based on tab value
    const getCategoryFromTab = (tab: number): 'hosts' | 'users' | 'security' => {
      if (tab === 0) return 'hosts';
      if (tab === 1) return 'users';
      return 'security';
    };
    const categoryFilter = getCategoryFromTab(tabValue);
    return availableReports
      .filter(report => report.category === categoryFilter)
      .filter(report => {
        // Filter out audit-log if user doesn't have VIEW_AUDIT_LOG permission
        if (report.id === 'audit-log' && !canViewAuditLog) {
          return false;
        }
        if (report.id === 'automatic-updates' && !automationLicensed) {
          return false;
        }
        return true;
      })
      .filter(report => {
        if (!searchTerm.trim()) return true;
        const searchValue = searchField === 'name' ? report.name : report.description;
        return searchValue.toLowerCase().includes(searchTerm.toLowerCase());
      });
  }, [tabValue, searchTerm, searchField, canViewAuditLog, automationLicensed, t]);

  const handleViewReport = (reportId: string) => {
    // Audit log has its own dedicated viewer component
    if (reportId === 'audit-log') {
      void navigate('/reports/audit-log');
    } else {
      void navigate(`/reports/${reportId}`);
    }
  };

  const handleGenerateReport = async (reportId: string) => {
    try {
      const response = await api.get(`/api/v1/reporting/generate/${reportId}`, {
        responseType: 'blob', // Important for binary data
      });

      // Get the filename from the Content-Disposition header
      const contentDisposition = response.headers['content-disposition'];
      const filename = contentDisposition
        ? contentDisposition.split('filename=')[1]?.replaceAll('"', '')
        : `${reportId}_${new Date().toISOString().slice(0, 10)}.pdf`;

      // Create blob and download
      const blob = new Blob([response.data], { type: 'application/pdf' });
      const url = globalThis.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      globalThis.URL.revokeObjectURL(url);

    } catch (error) {
      console.error('Error generating report:', error);
      // You might want to show a user-friendly error message here
      alert(
        t('reports.generateError', 'Error generating report: {{message}}', {
          message: error instanceof Error ? error.message : t('reports.unknownError', 'Unknown error'),
        }),
      );
    }
  };

  return (
    <div className="container">
      <Box sx={{ mb: 4 }}>
        <Typography variant="h4" component="h1" gutterBottom sx={{ fontWeight: 600 }}>
          <ReportIcon sx={{ mr: 1, verticalAlign: 'middle' }} />
          {t('reports.title', 'Reports')}
        </Typography>
        <Typography variant="body1" sx={{ color: 'text.secondary' }}>
          {t('reports.subtitle', 'Generate comprehensive reports for hosts, users, and system analytics')}
        </Typography>
      </Box>

      <Box sx={{ width: '100%' }}>
        <Box sx={{ borderBottom: 1, borderColor: 'divider' }}>
          <Tabs value={tabValue} onChange={handleTabChange} aria-label="reports tabs">
            <Tab label={t('reports.tabs.hosts', 'Hosts')} />
            <Tab label={t('reports.tabs.users', 'Users')} />
            <Tab label={t('reports.tabs.security', 'Security')} />
            {federationLicensed && (
              <Tab label={t('reports.tabs.federation', 'Federation')} />
            )}
          </Tabs>
        </Box>

        <TabPanel value={tabValue} index={0}>
          <Box sx={{ mb: 3, display: 'flex', gap: 2, alignItems: 'center' }}>
            <TextField
              label={t('reports.search.label', 'Search reports')}
              variant="outlined"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              size="small"
              sx={{ minWidth: 300 }}
              slotProps={{
                input: {
                  startAdornment: (
                    <InputAdornment position="start">
                      <SearchIcon />
                    </InputAdornment>
                  ),
                },
              }}
            />
            <FormControl size="small" sx={{ minWidth: 140 }}>
              <InputLabel>{t('reports.search.searchBy', 'Search by')}</InputLabel>
              <Select<'name' | 'description'>
                value={searchField}
                label={t('reports.search.searchBy', 'Search by')}
                onChange={(e) => setSearchField(e.target.value)}
              >
                <MenuItem value="name">{t('reports.search.name', 'Name')}</MenuItem>
                <MenuItem value="description">{t('reports.search.description', 'Description')}</MenuItem>
              </Select>
            </FormControl>
          </Box>

          <Grid container spacing={3}>
            {filteredReports.map((report) => (
              <ReportCard
                key={report.id}
                report={report}
                onView={handleViewReport}
                onGenerate={handleGenerateReport}
                canViewReport={canViewReport}
                canGeneratePdfReport={canGeneratePdfReport}
              />
            ))}
          </Grid>

          {filteredReports.length === 0 && (
            <Box sx={{ textAlign: 'center', py: 4 }}>
              <Typography variant="h6" sx={{ color: 'text.secondary' }}>
                {t('reports.noResults', 'No reports found matching your search')}
              </Typography>
            </Box>
          )}
        </TabPanel>

        <TabPanel value={tabValue} index={1}>
          <Box sx={{ mb: 3, display: 'flex', gap: 2, alignItems: 'center' }}>
            <TextField
              label={t('reports.search.label', 'Search reports')}
              variant="outlined"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              size="small"
              sx={{ minWidth: 300 }}
              slotProps={{
                input: {
                  startAdornment: (
                    <InputAdornment position="start">
                      <SearchIcon />
                    </InputAdornment>
                  ),
                },
              }}
            />
            <FormControl size="small" sx={{ minWidth: 140 }}>
              <InputLabel>{t('reports.search.searchBy', 'Search by')}</InputLabel>
              <Select<'name' | 'description'>
                value={searchField}
                label={t('reports.search.searchBy', 'Search by')}
                onChange={(e) => setSearchField(e.target.value)}
              >
                <MenuItem value="name">{t('reports.search.name', 'Name')}</MenuItem>
                <MenuItem value="description">{t('reports.search.description', 'Description')}</MenuItem>
              </Select>
            </FormControl>
          </Box>

          <Grid container spacing={3}>
            {filteredReports.map((report) => (
              <ReportCard
                key={report.id}
                report={report}
                onView={handleViewReport}
                onGenerate={handleGenerateReport}
                canViewReport={canViewReport}
                canGeneratePdfReport={canGeneratePdfReport}
              />
            ))}
          </Grid>

          {filteredReports.length === 0 && (
            <Box sx={{ textAlign: 'center', py: 4 }}>
              <Typography variant="h6" sx={{ color: 'text.secondary' }}>
                {t('reports.noResults', 'No reports found matching your search')}
              </Typography>
            </Box>
          )}
        </TabPanel>

        <TabPanel value={tabValue} index={2}>
          <Box sx={{ mb: 3, display: 'flex', gap: 2, alignItems: 'center' }}>
            <TextField
              label={t('reports.search.label', 'Search reports')}
              variant="outlined"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              size="small"
              sx={{ minWidth: 300 }}
              slotProps={{
                input: {
                  startAdornment: (
                    <InputAdornment position="start">
                      <SearchIcon />
                    </InputAdornment>
                  ),
                },
              }}
            />
            <FormControl size="small" sx={{ minWidth: 140 }}>
              <InputLabel>{t('reports.search.searchBy', 'Search by')}</InputLabel>
              <Select<'name' | 'description'>
                value={searchField}
                label={t('reports.search.searchBy', 'Search by')}
                onChange={(e) => setSearchField(e.target.value)}
              >
                <MenuItem value="name">{t('reports.search.name', 'Name')}</MenuItem>
                <MenuItem value="description">{t('reports.search.description', 'Description')}</MenuItem>
              </Select>
            </FormControl>
          </Box>

          <Grid container spacing={3}>
            {filteredReports.map((report) => (
              <ReportCard
                key={report.id}
                report={report}
                onView={handleViewReport}
                onGenerate={handleGenerateReport}
                canViewReport={canViewReport}
                canGeneratePdfReport={canGeneratePdfReport}
              />
            ))}
          </Grid>

          {filteredReports.length === 0 && (
            <Box sx={{ textAlign: 'center', py: 4 }}>
              <Typography variant="h6" sx={{ color: 'text.secondary' }}>
                {t('reports.noResults', 'No reports found matching your search')}
              </Typography>
            </Box>
          )}
        </TabPanel>

        {federationLicensed && (
          <TabPanel value={tabValue} index={3}>
            <FederationReportPanel />
          </TabPanel>
        )}
      </Box>
    </div>
  );
};

export default Reports;