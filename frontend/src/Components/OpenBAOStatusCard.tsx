// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import {
  Card,
  CardContent,
  CardHeader,
  Typography,
  Button,
  Grid,
  Chip,
  Box,
  Alert,
  CircularProgress,
  List,
  ListItem,
  ListItemText,
  Collapse
} from '@mui/material';
import {
  Security as SecurityIcon,
  CheckCircle as CheckCircleIcon,
  Warning as WarningIcon,
  Error as ErrorIcon,
  PlayArrow as PlayIcon,
  Stop as StopIcon,
  Refresh as RefreshIcon,
  ExpandMore as ExpandMoreIcon,
  ExpandLess as ExpandLessIcon,
  Lock as LockIcon,
  LockOpen as LockOpenIcon
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { openBAOService, OpenBAOStatus, OpenBAOConfig, OpenBAOOperationResult } from '../Services/openBAOService';
import AsyncButton from './AsyncButton';
import OpenBAOEscrowAlert from './OpenBAOEscrowAlert';

const OpenBAOStatusCard: React.FC = () => {
  const { t } = useTranslation();
  const [status, setStatus] = useState<OpenBAOStatus | null>(null);
  const [config, setConfig] = useState<OpenBAOConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [operationLoading, setOperationLoading] = useState(false);
  const [operationResult, setOperationResult] = useState<OpenBAOOperationResult | null>(null);
  const [showLogs, setShowLogs] = useState(false);

  // Load OpenBAO status and config (initial load with loading state)
  const loadData = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);

      const [statusData, configData] = await Promise.all([
        openBAOService.getStatus(),
        openBAOService.getConfig()
      ]);

      setStatus(statusData);
      setConfig(configData);
    } catch (err) {
      console.error('Failed to load OpenBAO data:', err);
      setError(t('openbao.loadError', 'Failed to load OpenBAO status'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  // Refresh only status data (background refresh without loading state)
  const refreshStatus = useCallback(async () => {
    try {
      setError(null);
      const statusData = await openBAOService.getStatus();
      setStatus(statusData);
    } catch (err) {
      console.error('Failed to refresh OpenBAO status:', err);
      // Don't show error for background refresh, just log it
    }
  }, []);

  useEffect(() => {
    void loadData();

    // Auto-refresh status only (not config) every 30 seconds to reduce flicker
    const interval = setInterval(refreshStatus, 30000);
    return () => clearInterval(interval);
  }, [loadData, refreshStatus]);

  const handleStart = useCallback(async () => {
    try {
      setOperationLoading(true);
      setOperationResult(null);

      const result = await openBAOService.start();
      setOperationResult(result);

      // Update status immediately
      setStatus(result.status);

      // Auto-clear result after 5 seconds
      setTimeout(() => {
        setOperationResult(null);
      }, 5000);
    } catch (err) {
      console.error('Failed to start OpenBAO:', err);
      setOperationResult({
        success: false,
        message: t('openbao.startError', 'Failed to start OpenBAO'),
        status: status!
      });
    } finally {
      setOperationLoading(false);
    }
  }, [status, t]);

  const handleStop = useCallback(async () => {
    try {
      setOperationLoading(true);
      setOperationResult(null);

      const result = await openBAOService.stop();
      setOperationResult(result);

      // Update status immediately
      setStatus(result.status);

      // Auto-clear result after 5 seconds
      setTimeout(() => {
        setOperationResult(null);
      }, 5000);
    } catch (err) {
      console.error('Failed to stop OpenBAO:', err);
      setOperationResult({
        success: false,
        message: t('openbao.stopError', 'Failed to stop OpenBAO'),
        status: status!
      });
    } finally {
      setOperationLoading(false);
    }
  }, [status, t]);

  const handleRefresh = useCallback(() => {
    void loadData();
  }, [loadData]);

  const handleSeal = useCallback(async () => {
    try {
      setOperationLoading(true);
      setOperationResult(null);

      const result = await openBAOService.seal();
      setOperationResult(result);

      // Update status immediately
      setStatus(result.status);

      // Auto-clear result after 5 seconds
      setTimeout(() => {
        setOperationResult(null);
      }, 5000);
    } catch (err) {
      console.error('Failed to seal OpenBAO:', err);
      setOperationResult({
        success: false,
        message: t('openbao.sealError', 'Failed to seal OpenBAO'),
        status: status!
      });
    } finally {
      setOperationLoading(false);
    }
  }, [status, t]);

  const handleUnseal = useCallback(async () => {
    try {
      setOperationLoading(true);
      setOperationResult(null);

      const result = await openBAOService.unseal();
      setOperationResult(result);

      // Update status immediately
      setStatus(result.status);

      // Auto-clear result after 5 seconds
      setTimeout(() => {
        setOperationResult(null);
      }, 5000);
    } catch (err) {
      console.error('Failed to unseal OpenBAO:', err);
      setOperationResult({
        success: false,
        message: t('openbao.unsealError', 'Failed to unseal OpenBAO'),
        status: status!
      });
    } finally {
      setOperationLoading(false);
    }
  }, [status, t]);

  const getStatusIcon = useMemo(() => {
    if (!status) return <WarningIcon color="disabled" />;

    if (!config?.enabled) {
      return <WarningIcon color="warning" />;
    }

    if (!status.running) {
      return <ErrorIcon color="error" />;
    }

    return <CheckCircleIcon color="success" />;
  }, [status, config]);

  const getStatusText = useMemo(() => {
    if (!status) return t('openbao.unknown', 'Unknown');

    if (!config?.enabled) {
      return t('openbao.disabled', 'Disabled');
    }

    if (!status.running) {
      return t('openbao.stopped', 'Stopped');
    }

    return t('openbao.running', 'Running');
  }, [status, config, t]);

  const getStatusColor = useMemo((): 'default' | 'success' | 'warning' | 'error' => {
    if (!status) return 'default';

    if (!config?.enabled) return 'warning';
    if (!status.running) return 'error';

    return 'success';
  }, [status, config]);


  // Helper function to render start/stop button
  const renderStartStopButton = useCallback(() => {
    const isRunning = status?.running;
    const isDisabled = operationLoading || !config?.enabled;
    const loadingIcon = <CircularProgress size={16} />;

    if (isRunning) {
      return (
        <AsyncButton
          variant="outlined"
          color="error"
          onClick={handleStop}
          disabled={isDisabled}
          startIcon={operationLoading ? loadingIcon : <StopIcon />}
        >
          {operationLoading ? t('openbao.stopping', 'Stopping...') : t('openbao.stop', 'Stop')}
        </AsyncButton>
      );
    }

    return (
      <AsyncButton
        variant="contained"
        color="success"
        onClick={handleStart}
        disabled={isDisabled}
        startIcon={operationLoading ? loadingIcon : <PlayIcon />}
      >
        {operationLoading ? t('openbao.starting', 'Starting...') : t('openbao.start', 'Start')}
      </AsyncButton>
    );
  }, [status?.running, config?.enabled, operationLoading, handleStart, handleStop, t]);

  // Helper function to render seal/unseal button
  const renderSealButton = useCallback(() => {
    const isRunning = status?.running;
    const sealedStatus = status?.sealed;

    if (!isRunning || sealedStatus === null) {
      return null;
    }

    const loadingIcon = <CircularProgress size={16} />;

    if (sealedStatus) {
      return (
        <Button
          variant="outlined"
          color="warning"
          onClick={handleUnseal}
          disabled={operationLoading || !config?.enabled || !config?.dev_mode}
          startIcon={operationLoading ? loadingIcon : <LockOpenIcon />}
        >
          {operationLoading ? t('openbao.unsealing', 'Unsealing...') : t('openbao.unseal', 'Unseal')}
        </Button>
      );
    }

    return (
      <Button
        variant="outlined"
        color="error"
        onClick={handleSeal}
        disabled={operationLoading || !config?.enabled}
        startIcon={operationLoading ? loadingIcon : <LockIcon />}
      >
        {operationLoading ? t('openbao.sealing', 'Sealing...') : t('openbao.seal', 'Seal')}
      </Button>
    );
  }, [status?.running, status?.sealed, config?.enabled, config?.dev_mode, operationLoading, handleSeal, handleUnseal, t]);

  // Helper function to render logs toggle button
  const renderLogsButton = useCallback(() => {
    const hasLogs = status?.recent_logs && status.recent_logs.length > 0;

    if (!hasLogs) {
      return null;
    }

    return (
      <Button
        variant="outlined"
        onClick={() => setShowLogs(!showLogs)}
        startIcon={showLogs ? <ExpandLessIcon /> : <ExpandMoreIcon />}
      >
        {showLogs ? t('openbao.hideLogs', 'Hide Logs') : t('openbao.showLogs', 'Show Logs')}
      </Button>
    );
  }, [status?.recent_logs, showLogs, t]);

  // Memoize action buttons to prevent unnecessary re-renders
  const actionButtons = useMemo(() => (
    <Box sx={{ mt: 2, display: 'flex', gap: 1, flexWrap: 'wrap' }}>
      {renderStartStopButton()}
      {renderSealButton()}
      <Button
        variant="outlined"
        onClick={handleRefresh}
        disabled={operationLoading}
        startIcon={<RefreshIcon />}
      >
        {t('common.refresh', 'Refresh')}
      </Button>
      {renderLogsButton()}
    </Box>
  ), [renderStartStopButton, renderSealButton, renderLogsButton, operationLoading, handleRefresh, t]);

  if (loading) {
    return (
      <Card>
        <CardHeader
          avatar={<SecurityIcon />}
          title={t('openbao.title', 'OpenBAO Vault')}
          subheader={t('openbao.subtitle', 'Secrets management and SSH key storage')}
        />
        <CardContent>
          <Box sx={{ display: 'flex', justifyContent: 'center', p: 2 }}>
            <CircularProgress />
          </Box>
        </CardContent>
      </Card>
    );
  }

  if (error) {
    return (
      <Card>
        <CardHeader
          avatar={<SecurityIcon />}
          title={t('openbao.title', 'OpenBAO Vault')}
          subheader={t('openbao.subtitle', 'Secrets management and SSH key storage')}
        />
        <CardContent>
          <Alert severity="error">{error}</Alert>
          <Box sx={{ mt: 2 }}>
            <Button variant="outlined" onClick={handleRefresh} startIcon={<RefreshIcon />}>
              {t('common.retry', 'Retry')}
            </Button>
          </Box>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader
        avatar={<SecurityIcon />}
        title={t('openbao.title', 'OpenBAO Vault')}
        subheader={t('openbao.subtitle', 'Secrets management and SSH key storage')}
        action={
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            {getStatusIcon}
            <Chip
              label={getStatusText}
              color={getStatusColor}
              size="small"
            />
          </Box>
        }
      />
      <CardContent>
        {status && config && (
          <Grid container spacing={2}>
            <Grid size={{ xs: 12, sm: 6 }}>
              <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                {t('openbao.serverUrl', 'Server URL')}
              </Typography>
              <Typography variant="body1">
                {config.url}
              </Typography>
            </Grid>

            <Grid size={{ xs: 12, sm: 6 }}>
              <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                {t('openbao.processId', 'Process ID')}
              </Typography>
              <Typography variant="body1">
                {status.pid || t('common.na', 'N/A')}
              </Typography>
            </Grid>

            <Grid size={{ xs: 12, sm: 6 }}>
              <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                {t('openbao.mountPath', 'Mount Path')}
              </Typography>
              <Typography variant="body1" sx={{ mb: 2 }}>
                {config.mount_path}
              </Typography>

              {/* Server Health - only show when running and health data is available */}
              {status?.running && status.health && (
                <Box>
                  {status.health.error ? (
                    <Alert severity="warning" sx={{ mt: 1 }}>
                      {status.health.error}
                    </Alert>
                  ) : (
                    <Box>
                      <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                        {t('openbao.serverHealth', 'Server Health')}:
                      </Typography>
                      <Grid container spacing={1}>
                        {Object.entries(status.health).map(([key, value]) => (
                          <Grid size={{ xs: 12 }} key={key}>
                            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                              {key}:
                            </Typography>
                            <Typography variant="body2" sx={{ ml: 1 }}>
                              {String(value)}
                            </Typography>
                          </Grid>
                        ))}
                      </Grid>
                    </Box>
                  )}
                </Box>
              )}
            </Grid>

            <Grid size={{ xs: 12, sm: 6 }}>
              <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                {t('openbao.operationalMode', 'Operational Mode')}
              </Typography>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
                <Chip
                  label={config.dev_mode ? t('openbao.development', 'Development') : t('openbao.production', 'Production')}
                  size="small"
                  color={config.dev_mode ? "warning" : "success"}
                />
              </Box>

              {/* Seal Status - only show when running and sealed status is available */}
              {status?.running && status.sealed !== null && (
                <Box>
                  <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                    {t('openbao.sealStatus', 'Seal Status')}
                  </Typography>
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                    <Chip
                      label={status.sealed ? t('openbao.sealed', 'Sealed') : t('openbao.unsealed', 'Unsealed')}
                      size="small"
                      color={status.sealed ? 'error' : 'success'}
                      icon={status.sealed ? <LockIcon /> : <LockOpenIcon />}
                    />
                  </Box>
                </Box>
              )}
            </Grid>


            {/* Is the unseal material escrowed? (28.5, 2026-12-22) */}
            <Grid size={{ xs: 12 }}>
              <OpenBAOEscrowAlert showUnknown />
            </Grid>

            {/* Automation secret values OpenBAO could not delete yet (28.5) */}
            {(status?.pending_secret_deletes ?? 0) > 0 && (
              <Grid size={{ xs: 12 }}>
                <Alert severity="warning" sx={{ mt: 1 }} data-testid="openbao-pending-secret-deletes">
                  {t(
                    'openbao.pendingSecretDeletes',
                    '{{count}} automation secret values are waiting to be deleted from OpenBAO. The server retries them automatically.',
                    { count: status?.pending_secret_deletes ?? 0 }
                  )}
                </Alert>
              </Grid>
            )}

            {/* Operation Result */}
            {operationResult && (
              <Grid size={{ xs: 12 }}>
                <Alert severity={operationResult.success ? 'success' : 'error'} sx={{ mt: 1 }}>
                  {operationResult.message}
                </Alert>
              </Grid>
            )}

            {/* Action Buttons */}
            <Grid size={{ xs: 12 }}>
              {actionButtons}

              {!config.enabled && (
                <Typography variant="caption" sx={{ color: 'text.secondary', mt: 1, display: 'block' }}>
                  {t('openbao.disabledNote', 'Enable OpenBAO in sysmanage.yaml to use vault features')}
                </Typography>
              )}
            </Grid>

            {/* Recent Logs */}
            <Grid size={{ xs: 12 }}>
              <Collapse in={showLogs}>
                <Box sx={{ mt: 2 }}>
                  <Typography variant="body2" gutterBottom sx={{ color: 'text.secondary' }}>
                    {t('openbao.recentLogs', 'Recent Logs')}:
                  </Typography>
                  <Box
                    sx={{
                      backgroundColor: '#2d2d2d',
                      color: '#ffffff',
                      p: 2,
                      borderRadius: 1,
                      overflow: 'auto',
                      fontSize: '0.75rem',
                      fontFamily: 'monospace',
                      maxHeight: 200
                    }}
                  >
                    {status.recent_logs && status.recent_logs.length > 0 ? (
                      <List dense>
                        {/* Using index in key because log entries may have duplicate content */}
                        {status.recent_logs.map((log, index) => (
                          <ListItem key={`log-${index}-${log.slice(0, 20)}`} disablePadding>
                            <ListItemText
                              primary={log}
                              slotProps={{
                                primary: {
                                  sx: {
                                    fontSize: '0.75rem',
                                    fontFamily: 'monospace',
                                    color: '#ffffff'
                                  }
                                }
                              }}
                            />
                          </ListItem>
                        ))}
                      </List>
                    ) : (
                      <Typography variant="body2" sx={{ color: '#ffffff' }}>
                        {t('openbao.noLogs', 'No recent logs available')}
                      </Typography>
                    )}
                  </Box>
                </Box>
              </Collapse>
            </Grid>
          </Grid>
        )}
      </CardContent>
    </Card>
  );
};

export default OpenBAOStatusCard;