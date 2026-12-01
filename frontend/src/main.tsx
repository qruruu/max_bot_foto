import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import AppealPhotoMap from './appeals/AppealPhotoMap';
import Application from './Application';
import { workspacePrefix } from './workspace';
import { ThemeProvider } from './theme';
import UpdateNotice from './UpdateNotice';
import './style.css';
import './theme.css';
import './filters.css';
import './notifications.css';
import './settings.css';
import './sidebar.css';
import './workspace-ui.css';
const workspace = workspacePrefix();
const photoMap = window.location.pathname === workspace + '/appeal-photo-map';

ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode><ThemeProvider><BrowserRouter basename={workspace || '/'}>{photoMap ? <AppealPhotoMap/> : <><Application/><UpdateNotice/></>}</BrowserRouter></ThemeProvider></React.StrictMode>);
