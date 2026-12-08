/**
 * Security Rules Specification Verification Matrix for PostWave
 * Documents expected PERMISSION_DENIED outcomes for the Dirty Dozen payloads.
 */
export interface DirtyDozenCase {
  id: number;
  name: string;
  operation: 'get' | 'list' | 'create' | 'update' | 'delete';
  path: string;
  authUid: string | null;
  emailVerified: boolean;
  payload?: Record<string, unknown>;
  expected: 'ALLOW' | 'PERMISSION_DENIED';
}

export const dirtyDozenCases: DirtyDozenCase[] = [
  {
    id: 1,
    name: 'Unauthenticated read on user profile',
    operation: 'get',
    path: '/users/userA',
    authUid: null,
    emailVerified: false,
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 2,
    name: 'Unverified email write on user profile',
    operation: 'create',
    path: '/users/userA',
    authUid: 'userA',
    emailVerified: false,
    payload: { uid: 'userA', email: 'a@example.com', displayName: 'User A' },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 3,
    name: 'Cross-user PII read on /users/{userId}',
    operation: 'get',
    path: '/users/userA',
    authUid: 'userB',
    emailVerified: true,
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 4,
    name: 'Shadow field injection (isAdmin: true)',
    operation: 'create',
    path: '/users/userA',
    authUid: 'userA',
    emailVerified: true,
    payload: { uid: 'userA', email: 'a@example.com', displayName: 'User A', isAdmin: true },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 5,
    name: 'Identity spoofing in post userId',
    operation: 'create',
    path: '/users/userA/posts/post1',
    authUid: 'userA',
    emailVerified: true,
    payload: { id: 'post1', userId: 'userB', content: 'hi', mediaType: 'text', status: 'DRAFT' },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 6,
    name: 'ID poisoning with invalid characters',
    operation: 'create',
    path: '/users/userA/posts/bad$id!',
    authUid: 'userA',
    emailVerified: true,
    payload: { id: 'bad$id!', userId: 'userA', content: 'hi', mediaType: 'text', status: 'DRAFT' },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 7,
    name: 'Client-spoofed createdAt timestamp',
    operation: 'create',
    path: '/users/userA/posts/post1',
    authUid: 'userA',
    emailVerified: true,
    payload: { id: 'post1', userId: 'userA', content: 'hi', mediaType: 'text', status: 'DRAFT', createdAt: '2020-01-01T00:00:00Z' },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 8,
    name: 'Immutable userId mutation on update',
    operation: 'update',
    path: '/users/userA/posts/post1',
    authUid: 'userA',
    emailVerified: true,
    payload: { userId: 'userB' },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 9,
    name: 'Oversized brandDoc content (>20000 chars)',
    operation: 'create',
    path: '/users/userA/brandDocs/doc1',
    authUid: 'userA',
    emailVerified: true,
    payload: { id: 'doc1', userId: 'userA', title: 'Spec', docType: 'GUIDELINE', content: 'x'.repeat(20001) },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 10,
    name: 'Unbounded mediaUrls array (>10 elements)',
    operation: 'create',
    path: '/users/userA/posts/post1',
    authUid: 'userA',
    emailVerified: true,
    payload: { id: 'post1', userId: 'userA', content: 'hi', mediaType: 'image', status: 'DRAFT', mediaUrls: Array(11).fill('https://example.com/a.jpg') },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 11,
    name: 'Terminal status downgrade (PUBLISHED -> DRAFT)',
    operation: 'update',
    path: '/users/userA/posts/post1',
    authUid: 'userA',
    emailVerified: true,
    payload: { status: 'DRAFT' },
    expected: 'PERMISSION_DENIED',
  },
  {
    id: 12,
    name: 'Cross-user list query on posts subcollection',
    operation: 'list',
    path: '/users/userA/posts',
    authUid: 'userB',
    emailVerified: true,
    expected: 'PERMISSION_DENIED',
  },
];
