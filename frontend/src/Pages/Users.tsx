// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useNavigate } from "react-router";
import React, { useEffect, useState, useCallback, useMemo } from 'react';
import { DataGrid, GridColDef, GridRowId } from '@mui/x-data-grid';
import { selectedIds, useSelectionModel } from '../utils/gridSelection';
import { useTranslation } from 'react-i18next';
import { useTablePageSize } from '../hooks/useTablePageSize';
import { useColumnVisibility } from '../hooks/useColumnVisibility';
import Box from '@mui/material/Box';
import Stack from '@mui/material/Stack';
import Button from '@mui/material/Button';
import AddIcon from '@mui/icons-material/Add';
import EditIcon from '@mui/icons-material/Edit';
import VisibilityIcon from '@mui/icons-material/Visibility';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogContentText from '@mui/material/DialogContentText';
import DialogTitle from '@mui/material/DialogTitle';
import TextField from '@mui/material/TextField';
import InputAdornment from '@mui/material/InputAdornment';
import IconButton from '@mui/material/IconButton';
import AccountCircle from '@mui/icons-material/AccountCircle';
import { SysManageUser, doAddUser, doDeleteUser, doGetUsers, doUnlockUser, doLockUser, doUpdateUser, doUploadUserImage, doGetUserImage, doDeleteUserImage } from '../Services/users'
import LockIcon from '@mui/icons-material/Lock';
import LockOpenIcon from '@mui/icons-material/LockOpen';
import PhotoCameraIcon from '@mui/icons-material/PhotoCamera';
import DeleteIcon from '@mui/icons-material/Delete';
import Avatar from '@mui/material/Avatar';
import SearchBox from '../Components/SearchBox';
import ColumnVisibilityButton from '../Components/ColumnVisibilityButton';
import { getUserPermissions, hasPermission, SecurityRoles } from '../Services/permissions';
import UserAdminToggle from '../Components/Users/UserAdminToggle';
import Chip from '@mui/material/Chip';
import InvitationsManager from '../Components/InvitationsManager';
import SelectionActionBar from '../Components/SelectionActionBar';
import { appLocale } from '../utils/locale';

const Users = () => {
    const [tableData, setTableData] = useState<SysManageUser[]>([]);
    const [filteredData, setFilteredData] = useState<SysManageUser[]>([]);
    const [selection, setSelection] = useState<GridRowId[]>([]);
    const selectionModel = useSelectionModel(selection);
    const [loading, setLoading] = useState<boolean>(true);
    const [addDialogOpen, setAddDialogOpen] = useState(false);
    const [editDialogOpen, setEditDialogOpen] = useState(false);
    const [dupeError, setDupeError] = useState<boolean>(false);
    const [editUser, setEditUser] = useState<SysManageUser | null>(null);
    const [editEmail, setEditEmail] = useState<string>('');
    const [editPassword, setEditPassword] = useState<string>('');
    const [editFirstName, setEditFirstName] = useState<string>('');
    const [editLastName, setEditLastName] = useState<string>('');
    const [editUserImageUrl, setEditUserImageUrl] = useState<string | null>(null);
    const [editImageLoading, setEditImageLoading] = useState<boolean>(false);
    const [searchTerm, setSearchTerm] = useState<string>('');
    const [searchColumn, setSearchColumn] = useState<string>('userid');

    // Permission states
    const [canLockUser, setCanLockUser] = useState<boolean>(false);
    const [canUnlockUser, setCanUnlockUser] = useState<boolean>(false);
    const [canAddUser, setCanAddUser] = useState<boolean>(false);
    const [canEditUser, setCanEditUser] = useState<boolean>(false);
    const [canDeleteUser, setCanDeleteUser] = useState<boolean>(false);
    // Administrator rights are not a role: only an administrator may grant them.
    const [viewerIsAdmin, setViewerIsAdmin] = useState<boolean>(false);

    const { t } = useTranslation();

    // Dynamic table page sizing based on window height
    const { pageSize, pageSizeOptions } = useTablePageSize({
        reservedHeight: 250, // Reduced to account for navbar + search box + buttons at bottom
        minRows: 5,
        maxRows: 100,
    });

    // Controlled pagination state for v7
    const [paginationModel, setPaginationModel] = useState({ page: 0, pageSize: 10 });

    // Update pagination when pageSize from hook changes
    useEffect(() => {
        setPaginationModel(prev => ({ ...prev, pageSize }));
    }, [pageSize]);

    // Ensure current page size is always in options to avoid MUI warning
    const safePageSizeOptions = useMemo(() => {
        const currentPageSize = paginationModel.pageSize;
        if (!pageSizeOptions.includes(currentPageSize)) {
            return [...pageSizeOptions, currentPageSize].sort((a, b) => a - b);
        }
        return pageSizeOptions;
    }, [pageSizeOptions, paginationModel.pageSize]);

    // Column visibility preferences
    const {
        hiddenColumns,
        setHiddenColumns,
        resetPreferences,
        getColumnVisibilityModel,
    } = useColumnVisibility('users-grid');

    const navigate = useNavigate();

    const columns: GridColDef[] = [
        { field: 'id', headerName: t('common.id', 'ID'), width: 70 },
        { field: 'userid', headerName: t('users.email'), width: 400 },
        { 
            field: 'is_locked', 
            headerName: t('users.status'), 
            width: 120,
            renderCell: (params) => (
                <Box sx={{ display: 'flex', alignItems: 'center' }}>
                    {params.value ? (
                        <>
                            <LockIcon color="error" sx={{ mr: 1 }} />
                            {t('users.locked')}
                        </>
                    ) : (
                        <>
                            <LockOpenIcon color="success" sx={{ mr: 1 }} />
                            {t('users.unlocked')}
                        </>
                    )}
                </Box>
            )
        },
        {
            field: 'is_admin',
            headerName: t('users.administrator', 'Administrator'),
            width: 150,
            renderCell: (params) => (params.value
                ? <Chip size="small" color="primary" label={t('users.administrator', 'Administrator')} />
                : null)
        },
        {
            field: 'actions',
            headerName: t('common.actions'),
            width: 100,
            sortable: false,
            filterable: false,
            renderCell: (params) => (
                <IconButton
                    color="primary"
                    size="small"
                    onClick={() => navigate(`/users/${params.row.id}`)}
                    title={t('common.view')}
                >
                    <VisibilityIcon />
                </IconButton>
            )
        }
    ];

    // Search columns configuration (excluding irrelevant columns)
    const searchColumns = [
        { field: 'userid', label: t('users.email') }
    ];

    const handleDelete = async () => {
        try {
            // Call the API to remove the selected rows
            const deletePromises = selection.map(id => {
                return doDeleteUser(id.toString());
            });
            
            await Promise.all(deletePromises);
            
            // Refresh the data from the server
            const updatedUsers = await doGetUsers();
            setTableData(updatedUsers);
            
            // Clear selection
            setSelection([]);
        } catch (error) {
            console.error('Error deleting users:', error);
        }
    };

    const updateUserInTable = (updatedUser: SysManageUser) => {
        setTableData(prevData =>
            prevData.map(user => user.id === updatedUser.id ? updatedUser : user)
        );
    };

    const handleUnlock = async () => {
        // Call the API to unlock the selected rows
        const promises = selection.map(async (selectedItem) => {
            if (!selectedItem || typeof selectedItem !== 'string' && typeof selectedItem !== 'number') {
                return;
            }
            let theID = selectedItem.toString();
            try {
                const updatedUser = await doUnlockUser(theID);
                updateUserInTable(updatedUser);
            } catch (error) {
                console.error('Error unlocking user:', error);
            }
        });

        // Wait for all operations to complete, then clear selection
        await Promise.all(promises);
        setSelection([]);
    };

    const handleLock = async () => {
        // Call the API to lock the selected rows
        const promises = selection.map(async (selectedItem) => {
            if (!selectedItem || typeof selectedItem !== 'string' && typeof selectedItem !== 'number') {
                return;
            }
            let theID = selectedItem.toString();
            try {
                const updatedUser = await doLockUser(theID);
                updateUserInTable(updatedUser);
            } catch (error) {
                console.error('Error locking user:', error);
            }
        });

        // Wait for all operations to complete, then clear selection
        await Promise.all(promises);
        setSelection([]);
    };

    const getSelectedUsersLockStatus = () => {
        const selectedUsers = filteredData.filter(user =>
            selection.includes(user.id)
        );
        return selectedUsers.some(user => user.is_locked);
    };

    const getSelectedUsersUnlockStatus = () => {
        const selectedUsers = filteredData.filter(user =>
            selection.includes(user.id)
        );
        return selectedUsers.some(user => !user.is_locked);
    };

    // Search functionality
    const performSearch = useCallback(() => {
        if (!searchTerm.trim()) {
            setFilteredData(tableData);
            return;
        }

        const filtered = tableData.filter(user => {
            const fieldValue = user[searchColumn as keyof SysManageUser];
            if (fieldValue === null || fieldValue === undefined) {
                return false;
            }
            return String(fieldValue).toLowerCase().includes(searchTerm.toLowerCase());
        });
        
        setFilteredData(filtered);
    }, [searchTerm, searchColumn, tableData]);

    // Update filtered data when table data changes or search is cleared
    React.useEffect(() => {
        if (searchTerm.trim()) {
            performSearch();
        } else {
            setFilteredData(tableData);
        }
    }, [tableData, searchTerm, searchColumn, performSearch]);

    // Check permissions
    useEffect(() => {
        const checkPermissions = async () => {
            const [lockUser, unlockUser, addUser, editUser, deleteUser] = await Promise.all([
                hasPermission(SecurityRoles.LOCK_USER),
                hasPermission(SecurityRoles.UNLOCK_USER),
                hasPermission(SecurityRoles.ADD_USER),
                hasPermission(SecurityRoles.EDIT_USER),
                hasPermission(SecurityRoles.DELETE_USER)
            ]);
            setCanLockUser(lockUser);
            setCanUnlockUser(unlockUser);
            setCanAddUser(addUser);
            setCanEditUser(editUser);
            setCanDeleteUser(deleteUser);
            setViewerIsAdmin((await getUserPermissions()).is_admin === true);
        };
        // Fail CLOSED and say so.  Unguarded, an expired session or a network
        // blip rejected here into an UNHANDLED promise: the permission flags
        // stayed false, the buttons stayed disabled, and nothing on screen
        // explained why.  See ROADMAP Phase 19 -- 16 call sites had this shape.
        checkPermissions().catch((error: unknown) => {
          console.error('Failed to resolve permissions:', error);
        });
    }, []);

    const handleClickOpen = () => {
        setAddDialogOpen(true);
    };

    const fetchEditUserImage = async (userId: string) => {
        if (editImageLoading) return;
        
        setEditImageLoading(true);
        try {
            const imageBlob = await doGetUserImage(userId);
            const imageUrl = globalThis.URL.createObjectURL(imageBlob);
            setEditUserImageUrl(imageUrl);
        } catch {
            console.debug('No profile image available for user or error fetching image');
            setEditUserImageUrl(null);
        } finally {
            setEditImageLoading(false);
        }
    };

    const handleEditClickOpen = () => {
        if (selection.length === 1) {
            const selectedUser = filteredData.find(user => Number(user.id) === Number(selection[0]));
            if (selectedUser) {
                setEditUser(selectedUser);
                setEditEmail(selectedUser.userid);
                setEditPassword('');
                setEditFirstName(selectedUser.first_name || '');
                setEditLastName(selectedUser.last_name || '');
                setEditUserImageUrl(null);
                setEditDialogOpen(true);
                // Fetch the user's profile image
                void fetchEditUserImage(selectedUser.id);
            }
        }
    };
    
    const handleClose = () => {
        setDupeError(false);
        setAddDialogOpen(false);
    };

    const handleEditClose = () => {
        setDupeError(false);
        setEditDialogOpen(false);
        setEditUser(null);
        setEditEmail('');
        setEditPassword('');
        setEditFirstName('');
        setEditLastName('');
        // Clean up image URL
        if (editUserImageUrl) {
            globalThis.URL.revokeObjectURL(editUserImageUrl);
        }
        setEditUserImageUrl(null);
        setEditImageLoading(false);
    };

    const handleEditImageUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        if (!file || !editUser) return;

        try {
            await doUploadUserImage(editUser.id, file);
            // Refresh the image
            await fetchEditUserImage(editUser.id);
        } catch (error) {
            console.error('Error uploading profile image:', error);
        }
    };

    const handleEditImageDelete = async () => {
        if (!editUser) return;

        try {
            await doDeleteUserImage(editUser.id);
            // Clear the current image
            if (editUserImageUrl) {
                globalThis.URL.revokeObjectURL(editUserImageUrl);
            }
            setEditUserImageUrl(null);
        } catch (error) {
            console.error('Error deleting profile image:', error);
        }
    };

    const getFirstInitial = (email: string): string => {
        if (!email) return '?';
        const beforeAt = email.split('@')[0];
        return beforeAt.charAt(0).toUpperCase();
    };

    useEffect(() => {
        if (!localStorage.getItem('bearer_token')) {
            void navigate("/login");
        }
        const loadUsers = async () => {
            try {
                setLoading(true);
                const response = await doGetUsers();
                setTableData(response);
            } catch (error) {
                console.error('Error loading users:', error);
            } finally {
                setLoading(false);
            }
        };
        void loadUsers();
    }, [navigate]);

    // Memoize column visibility model
    const columnVisibilityModel = useMemo(() => ({
        id: false,
        ...getColumnVisibilityModel(),
    }), [getColumnVisibilityModel]);

    return (
        <Box sx={{
            display: 'flex',
            flexDirection: 'column',
            height: 'calc(100vh - 120px)', // Full viewport height minus navbar and padding
            gap: 2,
            p: 2
        }}>
            {/* Search Box */}
            <Box sx={{ flexShrink: 0 }}>
                <SearchBox
                    searchTerm={searchTerm}
                    setSearchTerm={setSearchTerm}
                    searchColumn={searchColumn}
                    setSearchColumn={setSearchColumn}
                    columns={searchColumns}
                    placeholder={t('search.searchUsers', 'Search users')}
                />
            </Box>

            {/* Column Visibility Button */}
            <Box sx={{ mr: 2, display: 'flex', alignItems: 'center', justifyContent: 'flex-end', flexShrink: 0 }}>
                <ColumnVisibilityButton
                    columns={columns
                        .filter(col => col.field !== 'actions')
                        .map(col => ({ field: col.field, headerName: col.headerName || col.field }))}
                    hiddenColumns={hiddenColumns}
                    onColumnsChange={setHiddenColumns}
                    onReset={resetPreferences}
                />
            </Box>

            {/* DataGrid - flexGrow to fill available space */}
            <Box sx={{ flexGrow: 1, minHeight: 0 }}>
                <DataGrid
                    rows={filteredData}
                    columns={columns}
                    loading={loading}
                    paginationModel={paginationModel}
                    onPaginationModelChange={setPaginationModel}
                    initialState={{
                        sorting: {
                            sortModel: [{ field: 'userid', sort: 'asc'}],
                        },
                    }}
                    columnVisibilityModel={columnVisibilityModel}
                    autosizeOptions = {{
                        columns: ['userid'],
                        includeOutliers: true,
                        includeHeaders: true,
                    }}
                    pageSizeOptions={safePageSizeOptions}
                    checkboxSelection
                    rowSelectionModel={selectionModel}
                    disableRowSelectionExcludeModel
                    onRowSelectionModelChange={(model) => setSelection(selectedIds(model))}
                    localeText={{
                        paginationRowsPerPage: t('common.rowsPerPage'),
                        paginationDisplayedRows: ({ from, to, count }: { from: number, to: number, count: number }) => {
                            const countDisplay = count === -1 ? t('common.of') + ' ' + to : count;
                            return from + '-' + to + ' ' + t('common.of') + ' ' + countDisplay;
                        },
                        noRowsLabel: t('users.noRows'),
                        noResultsOverlayLabel: t('users.noResults'),
                        footerRowSelected: (count: number) =>
                            count === 1
                                ? `${count.toLocaleString(appLocale())} ${t('common.rowSelected')}`
                                : `${count.toLocaleString(appLocale())} ${t('common.rowsSelected')}`,
                    }}
                />
            </Box>

            {/* Selection action bar: Add/Edit/Lock/Unlock stay visible;
                Delete lives behind the overflow divider. */}
            <SelectionActionBar
                selectionCount={selection.length}
                onClearSelection={() => setSelection([])}
                extras={canAddUser ? <InvitationsManager /> : undefined}
                sx={{ flexShrink: 0, pb: 2 }}
                actions={[
                    {
                        id: 'add',
                        label: t('common.add'),
                        icon: <AddIcon />,
                        primary: true,
                        hidden: !canAddUser,
                        disabled: selection.length > 0,
                        disabledReason: t(
                            'users.clearSelectionToAdd',
                            'Clear the selection to add a user',
                        ),
                        onClick: handleClickOpen,
                    },
                    {
                        id: 'edit',
                        label: t('common.edit'),
                        icon: <EditIcon />,
                        primary: true,
                        hidden: !canEditUser,
                        disabled: selection.length !== 1,
                        disabledReason: t(
                            'common.requiresSingleSelection',
                            'Select exactly one row',
                        ),
                        onClick: handleEditClickOpen,
                    },
                    {
                        id: 'lock',
                        label: t('users.lockSelected'),
                        icon: <LockIcon />,
                        primary: true,
                        hidden: !canLockUser,
                        disabled: selection.length === 0 || !getSelectedUsersUnlockStatus(),
                        disabledReason: t(
                            'users.requiresUnlockedSelection',
                            'Select at least one unlocked user',
                        ),
                        onClick: handleLock,
                    },
                    {
                        id: 'unlock',
                        label: t('users.unlockSelected'),
                        icon: <LockOpenIcon />,
                        primary: true,
                        hidden: !canUnlockUser,
                        disabled: selection.length === 0 || !getSelectedUsersLockStatus(),
                        disabledReason: t(
                            'users.requiresLockedSelection',
                            'Select at least one locked user',
                        ),
                        onClick: handleUnlock,
                    },
                    {
                        id: 'delete',
                        label: `${t('common.delete')} ${t('common.selected')}`,
                        icon: <DeleteIcon />,
                        destructive: true,
                        hidden: !canDeleteUser,
                        disabled: selection.length === 0,
                        disabledReason: t(
                            'common.requiresSelection',
                            'Select at least one row',
                        ),
                        onClick: handleDelete,
                    },
                ]}
            />

            {/* Dialogs */}
            <Dialog
                open={addDialogOpen}
                onClose={handleClose}
                slotProps={{
                    paper: {
                        component: 'form',
                        onSubmit: (event: React.BaseSyntheticEvent) => {
                        event.preventDefault();
                        const formData = new FormData(event.currentTarget as HTMLFormElement);
                        const formJson = Object.fromEntries(formData.entries());
                        doAddUser(
                            true,
                            formJson.email as string,
                            '', // No password - will be set via email
                            formJson.firstName as string,
                            formJson.lastName as string
                        )
                        .then((result) => {
                            const newData: SysManageUser[] = tableData.filter(dataItem =>
                                dataItem && typeof dataItem === 'object' && dataItem.id
                            );
                            const newRow: SysManageUser = {
                                id: result.id,
                                active: result.active,
                                userid: result.userid,
                                password: result.password,
                                is_locked: result.is_locked,
                                failed_login_attempts: result.failed_login_attempts,
                                locked_at: result.locked_at,
                            };
                            newData.push(newRow);
                            setTableData(newData);
                            setDupeError(false);
                            handleClose();
                        })
                        .catch((error) => {
                            console.log('TheError: ' + error);
                            if (error === 'AxiosError: Request failed with status code 409') {
                                setDupeError(true);
                            }
                        });
                        },
                    },
                }}
            >
                <DialogTitle align="center">{t('users.addUser')}</DialogTitle>
                <DialogContent>
                    <DialogContentText>
                        {t('users.enterInfo', { defaultValue: 'Enter the new user\'s information below.' })}
                    </DialogContentText>
                    <DialogContentText sx={{ mt: 2, fontSize: '0.875rem', color: 'text.secondary' }}>
                        {t('users.emailNotification', { defaultValue: 'An email will be sent to the user with a secure link to set their initial password.' })}
                    </DialogContentText>
                    <Box component="section">&nbsp;</Box>
                    <TextField
                        autoFocus
                        required
                        fullWidth
                        margin="normal"
                        id="email"
                        name="email"
                        label={t('users.email')}
                        type="email"
                        variant="standard"
                        error={dupeError}
                        helperText={dupeError ? t('users.emailUnique', { defaultValue: 'Email address must be unique' }) : ""}
                        slotProps={{
                            input: {
                                startAdornment: (
                                    <InputAdornment position="start">
                                        <AccountCircle />
                                    </InputAdornment>
                                ),
                            },
                        }}
                    />
                    <TextField
                        fullWidth
                        margin="normal"
                        id="firstName"
                        name="firstName"
                        label={t('users.firstName', 'First Name')}
                        type="text"
                        variant="standard"
                    />
                    <TextField
                        fullWidth
                        margin="normal"
                        id="lastName"
                        name="lastName"
                        label={t('users.lastName', 'Last Name')}
                        type="text"
                        variant="standard"
                    />
                </DialogContent>
                <DialogActions>
                    <Button onClick={handleClose}>{t('common.cancel')}</Button>
                    <Button type="submit">{t('common.save')}</Button>
                </DialogActions>
            </Dialog>
            <Dialog
                key={editUser?.id ? String(editUser.id) : 'no-user'}
                open={editDialogOpen}
                onClose={handleEditClose}
                maxWidth="sm"
                fullWidth
                slotProps={{
                    paper: {
                        component: 'form',
                        onSubmit: (event: React.BaseSyntheticEvent) => {
                            event.preventDefault();
                            if (!editUser) return;

                            doUpdateUser(editUser.id, true, editEmail, editPassword, editFirstName, editLastName)
                            .then(() => {
                                updateUserInTable({
                                    ...editUser,
                                    userid: editEmail,
                                    password: editPassword
                                });
                                setDupeError(false);
                                handleEditClose();
                                setSelection([]);
                            })
                            .catch((error) => {
                                console.log('TheError: ' + error);
                                if (error === 'AxiosError: Request failed with status code 409') {
                                    setDupeError(true);
                                }
                            });
                        },
                    },
                }}
            >
                <DialogTitle align="center">{t('users.editUser')}</DialogTitle>
                <DialogContent>
                    <DialogContentText>
                        {t('users.editInfo', { defaultValue: 'Edit the user\'s information below.' })}
                    </DialogContentText>
                    
                    {/* Profile Image Section */}
                    <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', my: 3 }}>
                        <Avatar
                            src={editUserImageUrl || undefined}
                            sx={{
                                width: 120,
                                height: 120,
                                mb: 2,
                                bgcolor: editUserImageUrl ? 'transparent' : 'primary.main',
                                fontSize: '2rem',
                                fontWeight: 'bold',
                            }}
                        >
                            {!editUserImageUrl && getFirstInitial(editEmail)}
                        </Avatar>
                        
                        <Stack direction="row" spacing={2}>
                            <Button
                                variant="outlined"
                                component="label"
                                startIcon={<PhotoCameraIcon />}
                                size="small"
                            >
                                {t('profile.uploadImage', 'Upload Image')}
                                <input
                                    type="file"
                                    hidden
                                    accept="image/*"
                                    onChange={handleEditImageUpload}
                                />
                            </Button>
                            {editUserImageUrl && (
                                <Button
                                    variant="outlined"
                                    color="error"
                                    startIcon={<DeleteIcon />}
                                    size="small"
                                    onClick={handleEditImageDelete}
                                >
                                    {t('profile.deleteImage', 'Delete')}
                                </Button>
                            )}
                        </Stack>
                    </Box>
                    
                    <Box component="section">&nbsp;</Box>
                    <TextField
                        autoFocus
                        required
                        fullWidth
                        margin="normal"
                        id="email"
                        name="email"
                        label={t('users.email')}
                        type="email"
                        variant="standard"
                        value={editEmail}
                        onChange={(e) => setEditEmail(e.target.value)}
                        error={dupeError}
                        helperText={dupeError ? t('users.emailUnique', { defaultValue: 'Email address must be unique' }) : ""}
                        slotProps={{
                            input: {
                                startAdornment: (
                                    <InputAdornment position="start">
                                        <AccountCircle />
                                    </InputAdornment>
                                ),
                            },
                        }}
                    />
                    <TextField
                        fullWidth
                        margin="normal"
                        id="editFirstName"
                        name="editFirstName"
                        label={t('users.firstName', 'First Name')}
                        type="text"
                        variant="standard"
                        value={editFirstName}
                        onChange={(e) => setEditFirstName(e.target.value)}
                    />
                    <TextField
                        fullWidth
                        margin="normal"
                        id="editLastName"
                        name="editLastName"
                        label={t('users.lastName', 'Last Name')}
                        type="text"
                        variant="standard"
                        value={editLastName}
                        onChange={(e) => setEditLastName(e.target.value)}
                    />
                    <Box component="section">&nbsp;</Box>
                    <TextField
                        required
                        fullWidth
                        margin="normal"
                        id="password"
                        name="password"
                        label={t('users.newPassword', 'Enter new password')}
                        type="password"
                        variant="standard"
                        value={editPassword}
                        onChange={(e) => setEditPassword(e.target.value)}
                        placeholder={t('users.newPassword', { defaultValue: 'Enter new password' })}
                    />
                    {editUser && (
                        <UserAdminToggle
                            userId={String(editUser.id)}
                            isAdmin={editUser.is_admin === true}
                            canManage={viewerIsAdmin}
                            onChanged={(isAdmin) => {
                                const changed = { ...editUser, is_admin: isAdmin };
                                setEditUser(changed);
                                updateUserInTable(changed);
                            }}
                        />
                    )}
                </DialogContent>
                <DialogActions>
                    <Button onClick={handleEditClose}>{t('common.cancel')}</Button>
                    <Button type="submit">{t('common.save')}</Button>
                </DialogActions>
            </Dialog>
        </Box>
    );
}
 
export default Users;