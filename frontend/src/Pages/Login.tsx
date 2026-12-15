// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router";
import { useTranslation } from 'react-i18next';

import Button from "@mui/material/Button";
import TextField from "@mui/material/TextField";
import FormControlLabel from "@mui/material/FormControlLabel";
import Checkbox from "@mui/material/Checkbox";
import Link from "@mui/material/Link";
import Box from "@mui/material/Box";
import Typography from "@mui/material/Typography";
import Container from "@mui/material/Container";
import CircularProgress from "@mui/material/CircularProgress";
import Alert from "@mui/material/Alert";

import api from "../Services/api"
import LanguageSelector from "../Components/LanguageSelector"
import ForgotPasswordDialog from "../Components/ForgotPasswordDialog"
import SsoButtons from "../Components/Login/SsoButtons"
import MfaEmailCode from "../Components/Login/MfaEmailCode"
import { LoginEmailStep, LoginIdentity } from "../Components/Login/LoginEmailStep"
import type { LoginMethods } from "../Services/sso"
import { saveRememberedEmail, getRememberedEmail, clearRememberedEmail } from "../utils/cookieUtils"
import { clearPermissionsCache } from "../Services/permissions"
import { storeBearerToken } from "../Services/bearerToken";
import { isServerUnreachable, loginErrorMessage } from "./loginError";

interface LoginResponse {
  Authorization?: string;
  mfa_required?: boolean;
  pending_token?: string;
}

const Login = () => {
    const [input, setInput] = useState({
      userid: "",
      password: "",
    });
    const [rememberMe, setRememberMe] = useState(false);
    // Step one (email) until the server says how this address signs in.
    const [methods, setMethods] = useState<LoginMethods | null>(null);
    const [forgotPasswordOpen, setForgotPasswordOpen] = useState(false);
    const [isLoggingIn, setIsLoggingIn] = useState(false);
    // Why the last password login failed (server down vs bad password...).
    const [loginError, setLoginError] = useState<string | null>(null);
    // Phase 10.3 -- MFA challenge state.  When the password login succeeds
    // but the user has a second factor, the server returns
    // ``{mfa_required: true, pending_token: "..."}``.  We store the
    // pending token + user id and swap the form into the challenge view;
    // /api/auth/mfa/verify exchanges the pending token + TOTP code for a
    // real session token.
    const [mfaPendingToken, setMfaPendingToken] = useState<string | null>(null);
    const [mfaCode, setMfaCode] = useState("");
    const [mfaError, setMfaError] = useState<string | null>(null);
    const mfaCodeRef = useRef<HTMLInputElement>(null);
    const navigate = useNavigate();
    const { t } = useTranslation();

    // Load remembered email on component mount
    useEffect(() => {
      const rememberedEmail = getRememberedEmail();
      if (rememberedEmail) {
        setInput(prev => ({ ...prev, userid: rememberedEmail }));
        setRememberMe(true);
      }
    }, []);

    const finishLogin = (token: string) => {
      // Clear permissions cache before setting new credentials
      clearPermissionsCache();
      localStorage.setItem("userid", input.userid);
      storeBearerToken(token);
      if (rememberMe) {
        saveRememberedEmail(input.userid);
      } else {
        clearRememberedEmail();
      }
      void navigate("/");
      globalThis.location.reload();
    };

    const handleSubmitEvent = (e: { preventDefault: () => void; }) => {
      e.preventDefault();
      if (input.userid !== "" && input.password !== "") {
        setIsLoggingIn(true);
        setLoginError(null);
        api.post<LoginResponse>("/api/v1/login", {
          userid: input.userid,
          password: input.password
        })
        .then((response) => {
          if (response.data.mfa_required && response.data.pending_token) {
            // Step 2 of login: ask for TOTP / backup code.
            setMfaPendingToken(response.data.pending_token);
            setIsLoggingIn(false);
            return;
          }
          if (response.data.Authorization) {
            finishLogin(response.data.Authorization);
          }
        })
        .catch((err) => {
          // Error situation - clear out storage
          localStorage.removeItem("userid");
          localStorage.removeItem("bearer_token");
          setLoginError(loginErrorMessage(err, t));
          setIsLoggingIn(false);
        });
      }
    };

    // Back to the password step.  The reason goes in loginError: the
    // challenge view (and its mfaError) is gone once the token is cleared.
    const handleMfaExpired = () => {
      setMfaPendingToken(null);
      setMfaCode("");
      setMfaError(null);
      setLoginError(t('login.mfaExpired', 'Challenge expired -- please log in again.'));
    };

    const handleMfaSubmit = (e: { preventDefault: () => void }) => {
      e.preventDefault();
      if (!mfaPendingToken || mfaCode.trim() === "") return;
      setIsLoggingIn(true);
      setMfaError(null);
      api.post<LoginResponse>("/api/auth/mfa/verify", {
        pending_token: mfaPendingToken,
        code: mfaCode.trim(),
      })
        .then((response) => {
          if (response.data.Authorization) {
            finishLogin(response.data.Authorization);
          }
        })
        .catch((err) => {
          const status = err?.response?.status;
          if (status === 401) {
            // 401 from /verify means either the pending token expired
            // (kick user back to password step) or the TOTP / backup
            // code was wrong (let them retry).
            // ``reason`` is the server's untranslated code; ``detail`` is in
            // the user's language, so the English word is only a fallback
            // for a server that predates the code.
            const data = err?.response?.data || {};
            const detail = typeof data.detail === "string" ? data.detail : "";
            if (data.reason === "mfa_challenge_expired" || detail.toLowerCase().includes("expired")) {
              handleMfaExpired();
            } else {
              setMfaError(t('login.mfaInvalidCode', 'Invalid code. Try again or use a backup code.'));
            }
          } else if (isServerUnreachable(err)) {
            setMfaError(loginErrorMessage(err, t));
          } else {
            setMfaError(t('login.mfaError', 'Verification failed. Please try again.'));
          }
          setIsLoggingIn(false);
        });
    };

    const handleInput = (e: { target: { name: string; value: string; }; }) => {
      const { name, value } = e.target;
      setInput((prev) => ({
        ...prev,
        [name]: value,
      }));
    };

  // ------------------------------------------------------------------
  // MFA challenge view -- shown when the password step returned an
  // mfa_required response.  Rendered in place of the login form so the
  // user has nowhere to navigate until they finish the second factor.
  // ------------------------------------------------------------------
  if (mfaPendingToken) {
    return (
      <>
        <Box sx={{ position: "fixed", top: 20, right: 20, zIndex: 1000 }}>
          <LanguageSelector theme="light" />
        </Box>
        <Container component="main" maxWidth="sm">
          <Box
            sx={{
              boxShadow: 3,
              borderRadius: 2,
              px: 4,
              py: 6,
              marginTop: 8,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
            }}
          >
            <Typography component="h1" variant="h5" sx={{ mb: 1 }}>
              {t('login.mfaTitle', 'Two-Factor Authentication')}
            </Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2, textAlign: 'center' }}>
              {t('login.mfaPrompt', 'Enter the 6-digit code from your authenticator app, or one of your backup codes.')}
            </Typography>
            {mfaError && (
              <Alert severity="error" sx={{ width: '100%', mb: 2 }}>
                {mfaError}
              </Alert>
            )}
            <Box component="form" onSubmit={handleMfaSubmit} noValidate sx={{ mt: 1, width: '100%' }}>
              <TextField
                margin="normal"
                required
                fullWidth
                id="mfa-code"
                label={t('login.mfaCode', 'Verification code')}
                name="mfa-code"
                value={mfaCode}
                autoComplete="one-time-code"
                autoFocus
                inputRef={mfaCodeRef}
                slotProps={{ htmlInput: { inputMode: 'text', autoCapitalize: 'characters' } }}
                onChange={(e) => setMfaCode(e.target.value)}
              />
              <MfaEmailCode
                pendingToken={mfaPendingToken}
                onFocusCode={() => mfaCodeRef.current?.focus()}
                onExpired={handleMfaExpired}
              />
              <Button
                type="submit"
                fullWidth
                variant="contained"
                sx={{ mt: 3, mb: 2 }}
                disabled={isLoggingIn || mfaCode.trim() === ""}
                startIcon={isLoggingIn ? <CircularProgress size={20} color="inherit" /> : undefined}
              >
                {isLoggingIn ? t('login.verifying', 'Verifying...') : t('login.mfaVerify', 'Verify')}
              </Button>
              <Box sx={{ textAlign: 'center', mt: 2 }}>
                <Link
                  component="button"
                  variant="body2"
                  type="button"
                  onClick={(e) => {
                    e.preventDefault();
                    setMfaPendingToken(null);
                    setMfaCode("");
                    setMfaError(null);
                  }}
                >
                  {t('login.mfaCancel', 'Cancel and sign in again')}
                </Link>
              </Box>
            </Box>
          </Box>
        </Container>
      </>
    );
  }

  return (
    <>
      <Box
        sx={{
          position: "fixed",
          top: 20,
          right: 20,
          zIndex: 1000,
        }}
      >
        <LanguageSelector theme="light" />
      </Box>
      <Container component="main" maxWidth="sm">
        <Box
          sx={{
            boxShadow: 3,
            borderRadius: 2,
            px: 4,
            py: 6,
            marginTop: 8,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
          }}
        >
          <Typography component="h1" variant="h5" sx={{ mb: 2 }}>
            {t('login.title')}
          </Typography>
        {methods === null ? (
          <LoginEmailStep
            email={input.userid}
            onEmailChange={(userid) => setInput((prev) => ({ ...prev, userid }))}
            onMethods={setMethods}
          />
        ) : (
          <>
          <LoginIdentity
            email={input.userid}
            onChange={() => {
              setMethods(null);
              setInput((prev) => ({ ...prev, password: '' }));
            }}
          />
        {loginError && (
          <Alert severity="error" sx={{ width: '100%', mt: 2 }} data-testid="login-error">
            {loginError}
          </Alert>
        )}
        {methods.password && (
        <Box component="form" onSubmit={handleSubmitEvent} noValidate sx={{ mt: 1, width: '100%' }}>
          <TextField
            margin="normal"
            required
            fullWidth
            name="password"
            label={t('login.password')}
            type="password"
            id="password"
            value={input.password}
            autoComplete="current-password"
            autoFocus
            onChange={handleInput}
          />
          <FormControlLabel
            control={
              <Checkbox
                checked={rememberMe}
                onChange={(e) => setRememberMe(e.target.checked)}
                color="primary"
              />
            }
            label={t('login.remember', { defaultValue: 'Remember me' })}
          />
          <Button
            type="submit"
            fullWidth
            variant="contained"
            sx={{ mt: 3, mb: 2 }}
            disabled={isLoggingIn}
            startIcon={isLoggingIn ? <CircularProgress size={20} color="inherit" /> : undefined}
          >
            {isLoggingIn ? t('login.loggingIn', 'Logging in...') : t('login.submit')}
          </Button>
          <Box sx={{ textAlign: 'center', mt: 2 }}>
            <Link
              component="button"
              variant="body2"
              onClick={(e) => {
                e.preventDefault();
                setForgotPasswordOpen(true);
              }}
            >
              {t('login.forgotPassword', { defaultValue: 'Forgot password?' })}
            </Link>
          </Box>
        </Box>
        )}
          <SsoButtons providers={methods.providers} divider={methods.password} />
          </>
        )}
      </Box>
    </Container>

    <ForgotPasswordDialog
      open={forgotPasswordOpen}
      onClose={() => setForgotPasswordOpen(false)}
    />
    </>
  );
};

export default Login;
