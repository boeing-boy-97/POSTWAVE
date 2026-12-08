import { initializeApp, getApps, getApp } from 'firebase/app';
import { getAuth, GoogleAuthProvider, User as FirebaseUser } from 'firebase/auth';
import {
  getFirestore,
  doc,
  getDocFromServer,
  getDoc,
  setDoc,
  updateDoc,
  deleteDoc,
  collection,
  query,
  where,
  limit,
  getDocs,
  serverTimestamp,
} from 'firebase/firestore';
import firebaseConfig from '../../../firebase-applet-config.json';

const app = getApps().length ? getApp() : initializeApp(firebaseConfig);
export const db = getFirestore(app, firebaseConfig.firestoreDatabaseId);
export const auth = getAuth(app);
export const googleProvider = new GoogleAuthProvider();
googleProvider.setCustomParameters({ prompt: 'select_account' });

export enum OperationType {
  CREATE = 'create',
  UPDATE = 'update',
  DELETE = 'delete',
  LIST = 'list',
  GET = 'get',
  WRITE = 'write',
}

export interface FirestoreErrorInfo {
  error: string;
  operationType: OperationType;
  path: string | null;
  authInfo: {
    userId?: string | null;
    email?: string | null;
    emailVerified?: boolean | null;
    isAnonymous?: boolean | null;
    tenantId?: string | null;
    providerInfo?: {
      providerId?: string | null;
      email?: string | null;
    }[];
  };
}

export function handleFirestoreError(
  error: unknown,
  operationType: OperationType,
  path: string | null
): never {
  const errInfo: FirestoreErrorInfo = {
    error: error instanceof Error ? error.message : String(error),
    authInfo: {
      userId: auth.currentUser?.uid,
      email: auth.currentUser?.email,
      emailVerified: auth.currentUser?.emailVerified,
      isAnonymous: auth.currentUser?.isAnonymous,
      tenantId: auth.currentUser?.tenantId,
      providerInfo:
        auth.currentUser?.providerData?.map((provider) => ({
          providerId: provider.providerId,
          email: provider.email,
        })) || [],
    },
    operationType,
    path,
  };
  console.error('Firestore Error: ', JSON.stringify(errInfo));
  throw new Error(JSON.stringify(errInfo));
}

async function testConnection() {
  try {
    await getDocFromServer(doc(db, 'test', 'connection'));
  } catch (error) {
    if (error instanceof Error && error.message.includes('the client is offline')) {
      console.error('Please check your Firebase configuration.');
    }
  }
}
testConnection();

const VALID_ID_RE = /^[a-zA-Z0-9_-]+$/;
const sanitizeId = (raw: string): string => {
  const cleaned = String(raw || '').replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 128);
  return cleaned && VALID_ID_RE.test(cleaned) ? cleaned : 'doc_' + Date.now();
};

const clampStr = (val: unknown, maxLen: number): string =>
  typeof val === 'string' ? val.slice(0, maxLen) : '';

const clampStrList = (val: unknown, maxItems: number, itemMaxLen = 256): string[] =>
  Array.isArray(val)
    ? val
        .filter((item): item is string => typeof item === 'string' && item.length > 0)
        .slice(0, maxItems)
        .map((item) => item.slice(0, itemMaxLen))
    : [];

export async function syncUserProfileToFirestore(firebaseUser: FirebaseUser): Promise<void> {
  const uid = sanitizeId(firebaseUser.uid);
  const path = `users/${uid}`;
  const userRef = doc(db, 'users', uid);

  try {
    const snap = await getDoc(userRef);
    const email = clampStr(firebaseUser.email || '', 254);
    const displayName = clampStr(
      firebaseUser.displayName || email.split('@')[0] || 'Creator',
      120
    );
    const photoURL = clampStr(firebaseUser.photoURL || '', 1000);
    const providerId = firebaseUser.providerData?.[0]?.providerId === 'google.com' ? 'google.com' : 'password';

    if (!snap.exists()) {
      const payload: Record<string, unknown> = {
        uid,
        email,
        displayName,
        brandVoice: 'Professional, clear, insightful, and engaging',
        provider: providerId,
        createdAt: serverTimestamp(),
        updatedAt: serverTimestamp(),
      };
      if (photoURL) payload.photoURL = photoURL;
      await setDoc(userRef, payload);
    } else {
      const updatePayload: Record<string, unknown> = {
        displayName,
        email,
        provider: providerId,
        updatedAt: serverTimestamp(),
      };
      if (photoURL) updatePayload.photoURL = photoURL;
      await updateDoc(userRef, updatePayload);
    }
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, path);
  }
}

export async function updateBrandVoiceInFirestore(brandVoice: string): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid) return;
  const safeUid = sanitizeId(uid);
  const path = `users/${safeUid}`;
  try {
    await updateDoc(doc(db, 'users', safeUid), {
      brandVoice: clampStr(brandVoice, 2000),
      updatedAt: serverTimestamp(),
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.UPDATE, path);
  }
}

export async function getBrandVoiceFromFirestore(): Promise<string | null> {
  const uid = auth.currentUser?.uid;
  if (!uid) return null;
  const safeUid = sanitizeId(uid);
  const path = `users/${safeUid}`;
  try {
    const snap = await getDoc(doc(db, 'users', safeUid));
    return snap.exists() ? (snap.data()?.brandVoice as string) || null : null;
  } catch (error) {
    handleFirestoreError(error, OperationType.GET, path);
  }
}

export async function savePostToFirestore(post: any): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !post?.id) return;
  const safeUid = sanitizeId(uid);
  const postId = sanitizeId(post.id);
  const path = `users/${safeUid}/posts/${postId}`;

  const allowedMediaTypes = ['image', 'video', 'carousel', 'text'];
  const mediaType = allowedMediaTypes.includes(post.mediaType) ? post.mediaType : 'image';
  const allowedStatuses = ['DRAFT', 'SCHEDULED', 'PUBLISHING', 'PUBLISHED', 'PARTIALLY_PUBLISHED', 'FAILED', 'CANCELLED'];
  const status = allowedStatuses.includes(post.status) ? post.status : 'DRAFT';

  const payload: Record<string, unknown> = {
    id: postId,
    userId: safeUid,
    content: clampStr(post.content || '', 10000) || ' ',
    mediaType,
    mediaUrls: clampStrList(post.mediaUrls, 10, 1000),
    targetPlatforms: clampStrList(post.targetPlatforms, 12, 32),
    status,
    timezone: clampStr(post.timezone || 'UTC', 64),
    createdAt: serverTimestamp(),
    updatedAt: serverTimestamp(),
  };
  if (typeof post.scheduledAt === 'string' && post.scheduledAt.length > 0) {
    payload.scheduledAt = clampStr(post.scheduledAt, 64);
  }

  try {
    const existing = await getDoc(doc(db, 'users', safeUid, 'posts', postId));
    if (!existing.exists()) {
      await setDoc(doc(db, 'users', safeUid, 'posts', postId), payload);
    } else if (!['PUBLISHED', 'CANCELLED'].includes(existing.data()?.status)) {
      await updateDoc(doc(db, 'users', safeUid, 'posts', postId), {
        status,
        updatedAt: serverTimestamp(),
      });
    }
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, path);
  }
}

export async function deletePostFromFirestore(postIdRaw: string): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !postIdRaw) return;
  const safeUid = sanitizeId(uid);
  const postId = sanitizeId(postIdRaw);
  const path = `users/${safeUid}/posts/${postId}`;
  try {
    await deleteDoc(doc(db, 'users', safeUid, 'posts', postId));
  } catch (error) {
    handleFirestoreError(error, OperationType.DELETE, path);
  }
}

export async function listPostsFromFirestore(): Promise<any[]> {
  const uid = auth.currentUser?.uid;
  if (!uid) return [];
  const safeUid = sanitizeId(uid);
  const path = `users/${safeUid}/posts`;
  try {
    const q = query(
      collection(db, 'users', safeUid, 'posts'),
      where('userId', '==', safeUid),
      limit(50)
    );
    const snap = await getDocs(q);
    return snap.docs.map((d) => {
      const data = d.data();
      return {
        ...data,
        createdAt: data.createdAt?.toDate?.()?.toISOString?.() || new Date().toISOString(),
        updatedAt: data.updatedAt?.toDate?.()?.toISOString?.() || new Date().toISOString(),
      };
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.LIST, path);
  }
}

export async function saveTemplateToFirestore(template: any): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !template?.id) return;
  const safeUid = sanitizeId(uid);
  const templateId = sanitizeId(template.id);
  const path = `users/${safeUid}/templates/${templateId}`;
  try {
    await setDoc(doc(db, 'users', safeUid, 'templates', templateId), {
      id: templateId,
      userId: safeUid,
      title: clampStr(template.title || 'Untitled', 200),
      content: clampStr(template.content || '', 10000) || ' ',
      platforms: clampStrList(template.platforms, 12, 32),
      createdAt: serverTimestamp(),
      updatedAt: serverTimestamp(),
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.CREATE, path);
  }
}

export async function deleteTemplateFromFirestore(templateIdRaw: string): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !templateIdRaw) return;
  const safeUid = sanitizeId(uid);
  const templateId = sanitizeId(templateIdRaw);
  const path = `users/${safeUid}/templates/${templateId}`;
  try {
    await deleteDoc(doc(db, 'users', safeUid, 'templates', templateId));
  } catch (error) {
    handleFirestoreError(error, OperationType.DELETE, path);
  }
}

export async function listTemplatesFromFirestore(): Promise<any[]> {
  const uid = auth.currentUser?.uid;
  if (!uid) return [];
  const safeUid = sanitizeId(uid);
  const path = `users/${safeUid}/templates`;
  try {
    const q = query(
      collection(db, 'users', safeUid, 'templates'),
      where('userId', '==', safeUid),
      limit(50)
    );
    const snap = await getDocs(q);
    return snap.docs.map((d) => {
      const data = d.data();
      return {
        ...data,
        createdAt: data.createdAt?.toDate?.()?.toISOString?.() || new Date().toISOString(),
      };
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.LIST, path);
  }
}

export async function saveBrandDocToFirestore(docItem: any): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !docItem?.id) return;
  const safeUid = sanitizeId(uid);
  const docId = sanitizeId(docItem.id);
  const path = `users/${safeUid}/brandDocs/${docId}`;
  const allowedTypes = ['GUIDELINE', 'PRODUCT_SPEC', 'FAQ', 'WEBSITE', 'TOP_POST'];
  const docType = allowedTypes.includes(docItem.docType) ? docItem.docType : 'GUIDELINE';

  const payload: Record<string, unknown> = {
    id: docId,
    userId: safeUid,
    title: clampStr(docItem.title || 'Brand Document', 200),
    docType,
    content: clampStr(docItem.content || '', 20000) || ' ',
    tags: clampStrList(docItem.tags, 10, 64),
    createdAt: serverTimestamp(),
    updatedAt: serverTimestamp(),
  };
  if (typeof docItem.summary === 'string' && docItem.summary.length > 0) {
    payload.summary = clampStr(docItem.summary, 500);
  }

  try {
    await setDoc(doc(db, 'users', safeUid, 'brandDocs', docId), payload);
  } catch (error) {
    handleFirestoreError(error, OperationType.CREATE, path);
  }
}

export async function deleteBrandDocFromFirestore(docIdRaw: string): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !docIdRaw) return;
  const safeUid = sanitizeId(uid);
  const docId = sanitizeId(docIdRaw);
  const path = `users/${safeUid}/brandDocs/${docId}`;
  try {
    await deleteDoc(doc(db, 'users', safeUid, 'brandDocs', docId));
  } catch (error) {
    handleFirestoreError(error, OperationType.DELETE, path);
  }
}

export async function listBrandDocsFromFirestore(): Promise<any[]> {
  const uid = auth.currentUser?.uid;
  if (!uid) return [];
  const safeUid = sanitizeId(uid);
  const path = `users/${safeUid}/brandDocs`;
  try {
    const q = query(
      collection(db, 'users', safeUid, 'brandDocs'),
      where('userId', '==', safeUid),
      limit(50)
    );
    const snap = await getDocs(q);
    return snap.docs.map((d) => {
      const data = d.data();
      return {
        ...data,
        createdAt: data.createdAt?.toDate?.()?.toISOString?.() || new Date().toISOString(),
      };
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.LIST, path);
  }
}

export async function saveCampaignToFirestore(campaign: any): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !campaign?.id) return;
  const safeUid = sanitizeId(uid);
  const campaignId = sanitizeId(campaign.id);
  const path = `users/${safeUid}/campaigns/${campaignId}`;
  const allowedStatuses = ['DRAFT', 'ACTIVE', 'COMPLETED'];
  const status = allowedStatuses.includes(campaign.status) ? campaign.status : 'ACTIVE';
  const durationDays = Math.min(30, Math.max(1, Math.round(Number(campaign.durationDays) || 7)));

  try {
    const existing = await getDoc(doc(db, 'users', safeUid, 'campaigns', campaignId));
    if (!existing.exists()) {
      await setDoc(doc(db, 'users', safeUid, 'campaigns', campaignId), {
        id: campaignId,
        userId: safeUid,
        name: clampStr(campaign.name || 'Campaign', 200),
        objective: clampStr(campaign.objective || 'Growth', 1000),
        durationDays,
        targetPlatforms: clampStrList(campaign.targetPlatforms, 12, 32),
        status,
        createdAt: serverTimestamp(),
        updatedAt: serverTimestamp(),
      });
    } else if (existing.data()?.status !== 'COMPLETED') {
      await updateDoc(doc(db, 'users', safeUid, 'campaigns', campaignId), {
        status,
        updatedAt: serverTimestamp(),
      });
    }
  } catch (error) {
    handleFirestoreError(error, OperationType.WRITE, path);
  }
}

export async function deleteCampaignFromFirestore(campaignIdRaw: string): Promise<void> {
  const uid = auth.currentUser?.uid;
  if (!uid || !campaignIdRaw) return;
  const safeUid = sanitizeId(uid);
  const campaignId = sanitizeId(campaignIdRaw);
  const path = `users/${safeUid}/campaigns/${campaignId}`;
  try {
    await deleteDoc(doc(db, 'users', safeUid, 'campaigns', campaignId));
  } catch (error) {
    handleFirestoreError(error, OperationType.DELETE, path);
  }
}

export async function listCampaignsFromFirestore(): Promise<any[]> {
  const uid = auth.currentUser?.uid;
  if (!uid) return [];
  const safeUid = sanitizeId(uid);
  const path = `users/${safeUid}/campaigns`;
  try {
    const q = query(
      collection(db, 'users', safeUid, 'campaigns'),
      where('userId', '==', safeUid),
      limit(50)
    );
    const snap = await getDocs(q);
    return snap.docs.map((d) => {
      const data = d.data();
      return {
        ...data,
        sequence: Array.isArray(data.sequence) ? data.sequence : [],
        createdAt: data.createdAt?.toDate?.()?.toISOString?.() || new Date().toISOString(),
      };
    });
  } catch (error) {
    handleFirestoreError(error, OperationType.LIST, path);
  }
}
