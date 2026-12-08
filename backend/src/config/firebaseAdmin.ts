import fs from 'fs';
import path from 'path';
import { getApps, getApp, initializeApp, App } from 'firebase-admin/app';
import { getAuth, DecodedIdToken } from 'firebase-admin/auth';
import { logger } from '../utils/logger';

interface FirebaseAppletConfig {
  projectId?: string;
  firestoreDatabaseId?: string;
}

function loadFirebaseConfig(): FirebaseAppletConfig {
  const candidates = [
    path.resolve(__dirname, '..', '..', '..', 'firebase-applet-config.json'),
    path.resolve(process.cwd(), 'firebase-applet-config.json'),
  ];
  for (const configPath of candidates) {
    if (fs.existsSync(configPath)) {
      try {
        return JSON.parse(fs.readFileSync(configPath, 'utf-8'));
      } catch (err: any) {
        logger.warn('Failed to parse firebase-applet-config.json at %s: %s', configPath, err.message);
      }
    }
  }
  return {};
}

let firebaseAdminApp: App | null = null;

export function getFirebaseAdminApp(): App | null {
  if (firebaseAdminApp) return firebaseAdminApp;

  const cfg = loadFirebaseConfig();
  const projectId = cfg.projectId || process.env.FIREBASE_PROJECT_ID || '';

  if (!projectId || projectId === 'remixed-project-id') {
    return null;
  }

  firebaseAdminApp = getApps().length ? getApp() : initializeApp({ projectId });
  return firebaseAdminApp;
}

export async function verifyFirebaseIdToken(idToken: string): Promise<DecodedIdToken> {
  const app = getFirebaseAdminApp();
  if (!app) {
    throw new Error('Firebase project is not configured on the server.');
  }
  return getAuth(app).verifyIdToken(idToken);
}
