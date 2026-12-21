// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Every commercial antivirus product the host reported (2026-12-02: a host
// can run several -- Microsoft Defender in passive mode beside CrowdStrike
// Falcon, say), the one protecting it first.  Microsoft Defender reports
// every field; the other vendors' local tools report less, so for them only
// what they did report is shown.
//
// Signature age (2026-12-20): Defender's signature updates are no longer
// listed as pending Windows updates (Windows installs them itself, several
// a day).  Each product shows its signature version, engine version and
// age instead, with a warning when the server says the signatures are
// stale (older than signature_max_age_days, 3 -- the Malware page's rule).

import React, { useEffect, useState, useRef } from 'react';
import {
  Card,
  CardContent,
  Typography,
  Box,
  Chip,
  CircularProgress,
  Alert,
  Divider,
  Grid,
} from '@mui/material';
import SecurityIcon from '@mui/icons-material/Security';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import CancelIcon from '@mui/icons-material/Cancel';
import WarningIcon from '@mui/icons-material/Warning';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { CommercialAntivirusStatus, getCommercialAntivirusProducts } from '../Services/commercialAntivirusService';
import { appLocale } from '../utils/locale';

interface BooleanStatusProps {
  value: boolean | null;
  label: string;
}

const BooleanStatus: React.FC<BooleanStatusProps> = ({ value, label }) => {
  const { t } = useTranslation();

  if (value === null || value === undefined) {
    return (
      <Box sx={{ display: 'flex', alignItems: 'center', mb: 1 }}>
        <WarningIcon sx={{ mr: 1, fontSize: '1rem', color: 'gray.500' }} />
        <Typography variant="body2">
          {label}: {t('common.unknown', 'Unknown')}
        </Typography>
      </Box>
    );
  }
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', mb: 1 }}>
      {value ? (
        <CheckCircleIcon sx={{ mr: 1, fontSize: '1rem', color: 'success.main' }} />
      ) : (
        <CancelIcon sx={{ mr: 1, fontSize: '1rem', color: 'error.main' }} />
      )}
      <Typography variant="body2">
        {label}: {value ? t('common.enabled', 'Enabled') : t('common.disabled', 'Disabled')}
      </Typography>
    </Box>
  );
};

/** A product's running mode as a chip label, or null for normal / unknown. */
export const modeLabel = (t: TFunction, mode?: string | null): string | null => {
  switch (mode) {
    case 'passive': return t('security.commercialMode.passive', 'Passive mode (another product protects this host)');
    case 'edr_block': return t('security.commercialMode.edrBlock', 'EDR in block mode');
    case 'reduced_functionality': return t('security.commercialMode.reducedFunctionality', 'Reduced functionality mode');
    default: return null;
  }
};

/** Whether SysManage's malware scans can run this product's own scanner. */
export const scanLine = (t: TFunction, onDemand?: boolean | null): string | null => {
  if (onDemand === true) {
    return t('security.commercialScan.yes', "SysManage's malware scans also run this product's own scanner on this host.");
  }
  if (onDemand === false) {
    return t('security.commercialScan.no', "Status only: this product has no on-demand scan that SysManage can run on this host.");
  }
  return null;
};

interface ProductProps {
  product: CommercialAntivirusStatus;
  formatDate: (value: string | null) => string;
  formatDaysAgo: (value: number | null) => string;
}

const ProductDetails: React.FC<ProductProps> = ({ product, formatDate, formatDaysAgo }) => {
  const { t } = useTranslation();
  // Defender (and an older server's rows, which carry no vendor) report
  // every field; for the other vendors an unreported field is left out.
  const full = !product.vendor || product.vendor === 'defender';
  const shown = (value: unknown) => full || (value !== null && value !== undefined);
  const mode = modeLabel(t, product.mode);
  const scan = scanLine(t, product.on_demand_scan);
  const hasScanInfo = full || product.full_scan_age != null || product.quick_scan_age != null
    || product.full_scan_end_time != null;
  const hasSignatureInfo = full || !!product.signature_version || !!product.signature_last_updated
    || !!product.engine_version;
  const ageDays = product.signature_age_days;
  return (
    <>
      {/* Product Information */}
      <Box sx={{ mb: 2 }}>
        <Typography variant="body2" sx={{ fontWeight: 'bold', mb: 1 }}>
          {product.product_name}
        </Typography>
        {product.product_version && (
          <Typography variant="caption" color="textSecondary">
            {t('security.version', 'Version')}: {product.product_version}
          </Typography>
        )}
      </Box>

      {/* Status Chips */}
      <Box sx={{ mb: 2, display: 'flex', gap: 1, flexWrap: 'wrap' }}>
        {product.antivirus_enabled ? (
          <Chip
            label={t('security.protected', 'Protected')}
            color="success"
            size="small"
            icon={<CheckCircleIcon />}
          />
        ) : shown(product.antivirus_enabled) && (
          <Chip
            label={t('security.notProtected', 'Not Protected')}
            color="error"
            size="small"
            icon={<CancelIcon />}
          />
        )}
        {mode && (
          <Chip
            label={mode}
            color={product.mode === 'reduced_functionality' ? 'error' : 'warning'}
            size="small"
            variant="outlined"
          />
        )}
      </Box>
      {scan && (
        <Typography variant="caption" color="textSecondary" sx={{ display: 'block', mb: 2 }}>
          {scan}
        </Typography>
      )}

      {/* Protection Status */}
      <Grid container spacing={2}>
        <Grid size={{ xs: 12, md: 6 }}>
          <Typography variant="caption" sx={{ fontWeight: 'bold', display: 'block', mb: 1 }}>
            {t('security.protectionStatus', 'Protection Status')}
          </Typography>
          {shown(product.service_enabled) && (
            <BooleanStatus value={product.service_enabled} label={t('security.coreService', 'Core Service')} />
          )}
          {shown(product.antivirus_enabled) && (
            <BooleanStatus value={product.antivirus_enabled} label={t('security.antivirusProtection', 'Antivirus')} />
          )}
          {shown(product.antispyware_enabled) && (
            <BooleanStatus value={product.antispyware_enabled} label={t('security.antispyware', 'Antispyware')} />
          )}
          {shown(product.realtime_protection_enabled) && (
            <BooleanStatus
              value={product.realtime_protection_enabled}
              label={t('security.realtimeProtection', 'Real-time Protection')}
            />
          )}
          {shown(product.tamper_protection_enabled) && (
            <BooleanStatus
              value={product.tamper_protection_enabled}
              label={t('security.tamperProtection', 'Tamper Protection')}
            />
          )}
        </Grid>

        <Grid size={{ xs: 12, md: 6 }}>
          {hasScanInfo && (
            <>
              <Typography variant="caption" sx={{ fontWeight: 'bold', display: 'block', mb: 1 }}>
                {t('security.scanInformation', 'Scan Information')}
              </Typography>
              <Typography variant="body2" sx={{ mb: 1 }}>
                {t('security.lastFullScan', 'Last Full Scan')}: {formatDaysAgo(product.full_scan_age)}
              </Typography>
              <Typography variant="body2" sx={{ mb: 1 }}>
                {t('security.lastQuickScan', 'Last Quick Scan')}: {formatDaysAgo(product.quick_scan_age)}
              </Typography>
              {product.full_scan_end_time && (
                <Typography variant="caption" color="textSecondary" sx={{ display: 'block', mb: 1 }}>
                  {formatDate(product.full_scan_end_time)}
                </Typography>
              )}
            </>
          )}

          {hasSignatureInfo && (
            <>
              <Typography variant="caption" sx={{ fontWeight: 'bold', display: 'block', mt: hasScanInfo ? 2 : 0, mb: 1 }}>
                {t('security.signatureInformation', 'Signature Information')}
              </Typography>
              {product.signature_version && (
                <Typography variant="body2" sx={{ mb: 1 }}>
                  {t('security.version', 'Version')}: {product.signature_version}
                </Typography>
              )}
              {product.engine_version && (
                <Typography variant="body2" sx={{ mb: 1 }}>
                  {t('security.engineVersion', 'Engine Version')}: {product.engine_version}
                </Typography>
              )}
              {ageDays !== null && ageDays !== undefined && (
                <Typography
                  variant="body2"
                  sx={{ mb: 1 }}
                  color={product.signature_stale ? 'warning.main' : undefined}
                  data-testid="signature-age"
                >
                  {t('security.signatureAge', 'Signature Age')}: {formatDaysAgo(Math.floor(ageDays))}
                </Typography>
              )}
              {product.signature_last_updated && (
                <Typography variant="caption" color="textSecondary" sx={{ display: 'block' }}>
                  {t('security.lastUpdated', 'Last Updated')}: {formatDate(product.signature_last_updated)}
                </Typography>
              )}
              {product.signature_stale && (
                <Alert severity="warning" sx={{ mt: 1 }} data-testid="signature-stale">
                  {t(
                    'security.signaturesStale',
                    'The signatures are out of date: they were last updated more than {{days}} days ago, so this product may miss newer malware. Check that this host can download its signature updates.',
                    { days: product.signature_max_age_days ?? 3 },
                  )}
                </Alert>
              )}
            </>
          )}
        </Grid>
      </Grid>
    </>
  );
};

interface CommercialAntivirusStatusCardProps {
  hostId: string;
  refreshTrigger?: number;
  sx?: object;
}

const CommercialAntivirusStatusCard: React.FC<CommercialAntivirusStatusCardProps> = ({
  hostId,
  refreshTrigger = 0,
  sx = {},
}) => {
  const { t } = useTranslation();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [products, setProducts] = useState<CommercialAntivirusStatus[]>([]);
  const isInitialLoad = useRef(true);

  useEffect(() => {
    const fetchStatus = async () => {
      if (isInitialLoad.current) {
        setLoading(true);
      }
      setError(null);
      try {
        const data = await getCommercialAntivirusProducts(hostId);
        setProducts(data);
        isInitialLoad.current = false;
      } catch (err) {
        console.error('Error fetching commercial antivirus status:', err);
        setError(t('security.commercialAntivirusError', 'Failed to load commercial antivirus status'));
      } finally {
        setLoading(false);
      }
    };

    if (hostId) {
      void fetchStatus();
    }
  }, [hostId, t, refreshTrigger]);

  // Auto-refresh every 30 seconds
  useEffect(() => {
    if (!hostId) return;

    const intervalId = setInterval(async () => {
      try {
        const data = await getCommercialAntivirusProducts(hostId);
        setProducts(data);
      } catch (err) {
        console.error('Error refreshing commercial antivirus status:', err);
      }
    }, 30000); // 30 seconds

    return () => clearInterval(intervalId);
  }, [hostId]);

  const formatDate = (dateString: string | null): string => {
    if (!dateString) return t('common.notAvailable', 'N/A');
    try {
      // Database stores naive UTC datetime, so append 'Z' to indicate UTC
      const utcString = dateString.endsWith('Z') ? dateString : dateString + 'Z';
      const date = new Date(utcString);
      return date.toLocaleString(appLocale());
    } catch {
      return t('common.notAvailable', 'N/A');
    }
  };

  const formatDaysAgo = (days: number | null): string => {
    if (days === null || days === undefined) return t('common.notAvailable', 'N/A');
    // Windows Defender uses 4294967295 (2^32-1) to indicate "never scanned"
    if (days >= 4294967295) return t('security.never', 'Never');
    if (days === 0) return t('security.today', 'Today');
    if (days === 1) return t('security.yesterday', 'Yesterday');
    return t('security.daysAgo', '{{days}} days ago', { days });
  };

  const title = (
    <Typography variant="subtitle1" sx={{ display: 'flex', alignItems: 'center', fontWeight: 'bold', fontSize: '1.1rem', mb: 2 }}>
      <SecurityIcon sx={{ mr: 1 }} />
      {t('security.commercialAntivirus', 'Antivirus - Commercial')}
    </Typography>
  );

  if (loading) {
    return (
      <Card sx={sx}>
        <CardContent>
          {title}
          <Box sx={{ display: 'flex', justifyContent: 'center', py: 2 }}>
            <CircularProgress />
          </Box>
        </CardContent>
      </Card>
    );
  }

  if (error) {
    return (
      <Card sx={sx}>
        <CardContent>
          {title}
          <Alert severity="error">{error}</Alert>
        </CardContent>
      </Card>
    );
  }

  const listed = products.filter(product => product.product_name);
  const lastUpdated = listed.length ? listed[0].last_updated : null;

  return (
    <Card sx={sx}>
      <CardContent>
        {title}

        {listed.length ? (
          <>
            {listed.map((product, index) => (
              <Box key={product.id}>
                {index > 0 && <Divider sx={{ my: 2 }} />}
                <ProductDetails product={product} formatDate={formatDate} formatDaysAgo={formatDaysAgo} />
              </Box>
            ))}

            {/* Last Updated */}
            <Box sx={{ mt: 2, pt: 2, borderTop: 1, borderColor: 'divider' }}>
              <Typography variant="caption" color="textSecondary">
                {t('security.statusLastUpdated', 'Status last updated')}: {formatDate(lastUpdated)}
              </Typography>
            </Box>
          </>
        ) : (
          <Box sx={{ display: 'flex', alignItems: 'center', py: 2 }}>
            <WarningIcon sx={{ mr: 1, color: 'warning.main' }} />
            <Typography variant="body2" color="textSecondary">
              {t('security.noCommercialAntivirusDetected', 'No commercial antivirus detected')}
            </Typography>
          </Box>
        )}
      </CardContent>
    </Card>
  );
};

export default CommercialAntivirusStatusCard;
