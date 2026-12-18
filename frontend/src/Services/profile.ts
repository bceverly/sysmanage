// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * API service for user profile management
 */

import axiosInstance from './api';
import { isBearerToken, storeBearerToken } from './bearerToken';

export interface ProfileData {
    userid: string;
    first_name?: string;
    last_name?: string;
    active: boolean;
    password_requirements: string;
    has_profile_image?: boolean;
    profile_image_uploaded_at?: string;
}

export interface ProfileUpdateData {
    first_name?: string;
    last_name?: string;
}

export interface PasswordChangeData {
    current_password: string;
    new_password: string;
    confirm_password: string;
}

export interface PasswordChangeResponse {
    message: string;
    // A password change ends every other session of the account; this one
    // continues on the new token the server returns.
    Authorization?: string;
}

export const getProfile = async (): Promise<ProfileData> => {
    const response = await axiosInstance.get('/api/v1/profile');
    return response.data;
};

export const updateProfile = async (profileData: ProfileUpdateData): Promise<ProfileData> => {
    const response = await axiosInstance.put('/api/v1/profile', profileData);
    return response.data;
};

export const changePassword = async (passwordData: PasswordChangeData): Promise<PasswordChangeResponse> => {
    const response = await axiosInstance.put('/api/v1/profile/password', passwordData);
    if (isBearerToken(response.data?.Authorization)) {
        storeBearerToken(response.data.Authorization);
    }
    return response.data;
};