// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useParams, useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import {
  Box,
  Button,
  CircularProgress,
  Alert,
} from '@mui/material';

import {
  ArrowBack as BackIcon,
  GetApp as DownloadIcon,
} from '@mui/icons-material';
import api from '../Services/api';

const ReportViewer: React.FC = () => {
  const { reportId } = useParams<{ reportId: string }>();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const [htmlContent, setHtmlContent] = useState<string>('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const timeoutRef = useRef<number | null>(null);

  const fetchReportHtml = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);

      const response = await api.get(`/api/v1/reporting/view/${reportId}`, {
        responseType: 'text', // Important: get raw HTML
      });

      setHtmlContent(response.data);
    } catch (error: unknown) {
      console.error('Error fetching report:', error);
      const errorMessage = error && typeof error === 'object' && 'response' in error
        ? (error as { response?: { data?: { detail?: string } } }).response?.data?.detail || t('reportViewer.loadError', 'Failed to load report')
        : t('reportViewer.loadError', 'Failed to load report');
      setError(errorMessage);
    } finally {
      setLoading(false);
    }
  }, [reportId, t]);

  useEffect(() => {
    if (reportId) {
      void fetchReportHtml();
    }
  }, [reportId, fetchReportHtml]);

  // Cleanup timeout on unmount
  useEffect(() => {
    return () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current);
      }
    };
  }, []);

  const handleGeneratePdf = async () => {
    try {
      const response = await api.get(`/api/v1/reporting/generate/${reportId}`, {
        responseType: 'blob', // Important for binary data
      });

      // Create blob and download
      const blob = new Blob([response.data], { type: 'application/pdf' });
      const url = globalThis.URL.createObjectURL(blob);

      // Open in new tab instead of downloading
      globalThis.open(url, '_blank');

      // Clean up the URL object
      timeoutRef.current = setTimeout(() => globalThis.URL.revokeObjectURL(url), 100);

    } catch (error: unknown) {
      console.error('Error generating PDF:', error);
      const errorMessage = error && typeof error === 'object' && 'response' in error
        ? (error as { response?: { data?: { detail?: string } } }).response?.data?.detail || t('reportViewer.unknownError', 'Unknown error')
        : t('reportViewer.unknownError', 'Unknown error');
      alert(t('reportViewer.pdfError', 'Error generating PDF: {{message}}', { message: errorMessage }));
    }
  };

  const handleGoBack = () => {
    // Determine the category based on reportId
    const userReports = ['users-list'];
    const securityReports = ['user-rbac', 'audit-log'];

    const isUserReport = reportId && userReports.includes(reportId);
    const isSecurityReport = reportId && securityReports.includes(reportId);

    // Navigate to the appropriate tab
    if (isUserReport) {
      void navigate('/reports#users');
    } else if (isSecurityReport) {
      void navigate('/reports#security');
    } else {
      void navigate('/reports#hosts');
    }
  };

  if (loading) {
    return (
      <Box
        sx={{
          display: 'flex',
          justifyContent: 'center',
          alignItems: 'center',
          minHeight: '400px'
        }}
      >
        <CircularProgress />
      </Box>
    );
  }

  if (error) {
    return (
      <Box sx={{ p: 3 }}>
        <Box sx={{ mb: 3, display: 'flex', alignItems: 'center', gap: 2 }}>
          <Button
            variant="outlined"
            startIcon={<BackIcon />}
            onClick={handleGoBack}
          >
            {t('common.back', 'Back')}
          </Button>
        </Box>

        <Alert severity="error">
          {error}
        </Alert>
      </Box>
    );
  }

  return (
    <Box sx={{ p: 3 }}>
      {/* Header with Back and PDF buttons */}
      <Box sx={{ mb: 3, display: 'flex', alignItems: 'center', gap: 2, justifyContent: 'space-between' }}>
        <Button
          variant="outlined"
          startIcon={<BackIcon />}
          onClick={handleGoBack}
        >
          {t('common.back', 'Back')}
        </Button>

        <Button
          variant="contained"
          startIcon={<DownloadIcon />}
          onClick={handleGeneratePdf}
        >
          {t('reports.generatePdf', 'Generate PDF')}
        </Button>
      </Box>

      {/* Report Content */}
      <Box
        sx={{
          border: '1px solid #ddd',
          borderRadius: 2,
          overflow: 'hidden',
          backgroundColor: 'white',
          minHeight: '600px'
        }}
      >
        {/* 28.5: an empty sandbox -- the report holds host names, package
            names and other text agents report; nothing in it may run script
            on the console's origin. */}
        <iframe
          sandbox=""
          srcDoc={htmlContent}
          style={{
            width: '100%',
            height: '80vh',
            border: 'none',
            minHeight: '600px'
          }}
          title={t('reportViewer.iframeTitle', 'Report Content')}
        />
      </Box>
    </Box>
  );
};

export default ReportViewer;