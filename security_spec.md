# Security Specification — PostWave Firestore Rules

## 1. Data Invariants
1. A `UserProfile` document at `/users/{userId}` can only be read or written by the verified owner (`request.auth.uid == userId` and `request.auth.token.email_verified == true`), and `uid` must equal `userId`.
2. Subcollections (`/users/{userId}/posts/{postId}`, `/users/{userId}/templates/{templateId}`, `/users/{userId}/brandDocs/{docId}`, `/users/{userId}/campaigns/{campaignId}`) are strictly bound to the parent `{userId}`: `userId` in document data must equal `request.auth.uid`, and the parent `/users/{userId}` document must exist on creation (`exists(...)`).
3. Immutable ownership and identity fields (`uid`, `userId`, `id`, `createdAt`) cannot be modified after creation.
4. Timestamps (`createdAt` on create, `updatedAt` on create and update) must strictly equal `request.time`.
5. Terminal post status (`PUBLISHED`, `CANCELLED`) and terminal campaign status (`COMPLETED`) cannot transition back to active states via client updates.
6. All strings are bounded by `.size()` limits and all arrays are bounded by `.size() <= 10` with element type checks.

## 2. The "Dirty Dozen" Adversarial Payloads
1. **Unauthenticated read/write**: Read `/users/u1` with `auth: null` -> `PERMISSION_DENIED`.
2. **Unverified email write**: Create `/users/u1` with `email_verified: false` -> `PERMISSION_DENIED`.
3. **Cross-user PII read**: User `u2` attempts `get` on `/users/u1` -> `PERMISSION_DENIED`.
4. **Shadow/ghost field injection**: Create `/users/u1` with extra field `isAdmin: true` -> `PERMISSION_DENIED`.
5. **Identity spoofing**: User `u1` creates `/users/u1/posts/p1` with `userId: "u2"` -> `PERMISSION_DENIED`.
6. **ID poisoning**: Create `/users/u1/posts/bad$id` with invalid characters or >128 chars -> `PERMISSION_DENIED`.
7. **Timestamp spoofing**: Create `/users/u1/posts/p1` with `createdAt: Timestamp(2020-01-01)` instead of `request.time` -> `PERMISSION_DENIED`.
8. **Immutable field tampering**: Update `/users/u1/posts/p1` changing `userId` or `createdAt` -> `PERMISSION_DENIED`.
9. **Value poisoning (oversized string)**: Create `/users/u1/brandDocs/d1` with `content` > 20000 chars -> `PERMISSION_DENIED`.
10. **Unbounded array attack**: Create `/users/u1/posts/p1` with 25 items in `mediaUrls` -> `PERMISSION_DENIED`.
11. **Terminal state bypass**: Update a `PUBLISHED` post back to `DRAFT` -> `PERMISSION_DENIED`.
12. **Blanket list scraping**: User `u2` lists `/users/u1/posts` -> `PERMISSION_DENIED`.
