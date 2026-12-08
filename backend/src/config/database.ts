import crypto from 'crypto';
import { logger } from '../utils/logger';

declare global {
  var prisma: any | undefined;
}

type RecordMap = Record<string, any[]>;

function createInMemoryPrisma() {
  const store: RecordMap = {
    user: [],
    session: [],
    account: [],
    post: [],
    postAccount: [],
    brandDocument: [],
    campaign: [],
    template: [],
    aIContent: [],
    analytics: [],
    job: [],
  };

  const normalizeModel = (name: string): string => {
    const lower = name.toLowerCase();
    for (const key of Object.keys(store)) {
      if (key.toLowerCase() === lower) return key;
    }
    store[name] = store[name] || [];
    return name;
  };

  const applyDefaults = (model: string, data: Record<string, any>) => {
    const now = new Date();
    const base: Record<string, any> = {
      id: data.id || crypto.randomUUID(),
      createdAt: data.createdAt || now,
      updatedAt: data.updatedAt || now,
    };

    if (model === 'user') {
      base.brandVoice = 'Professional, clear, insightful, and engaging';
    } else if (model === 'account') {
      base.followerCount = 0;
      base.status = 'CONNECTED';
      base.connectedAt = data.connectedAt || now;
    } else if (model === 'post') {
      base.mediaUrls = '[]';
      base.mediaType = 'image';
      base.status = 'DRAFT';
      base.timezone = 'UTC';
      base.targetPlatforms = '[]';
      base.qualityScore = 92;
      base.retryCount = 0;
    } else if (model === 'postAccount') {
      base.status = 'PENDING';
    } else if (model === 'brandDocument') {
      base.docType = 'GUIDELINE';
      base.tags = '[]';
    } else if (model === 'campaign') {
      base.objective = 'Product Launch & Growth';
      base.durationDays = 7;
      base.targetPlatforms = '[]';
      base.status = 'ACTIVE';
    } else if (model === 'aIContent') {
      base.suggestedHashtags = '[]';
      base.variations = '[]';
      base.qualityScore = 90;
    } else if (model === 'analytics') {
      base.impressions = 0;
      base.reach = 0;
      base.likes = 0;
      base.comments = 0;
      base.shares = 0;
      base.clicks = 0;
      base.engagementRate = 0;
      base.recordedAt = data.recordedAt || now;
    } else if (model === 'job') {
      base.status = 'PENDING';
      base.attempts = 0;
      base.maxAttempts = 3;
    }

    return { ...base, ...data };
  };

  const matchesWhere = (record: any, where?: Record<string, any>): boolean => {
    if (!where) return true;
    for (const [key, condition] of Object.entries(where)) {
      if (condition === undefined) continue;

      // Composite unique keys like userId_platform_platformAccountId
      if (key.includes('_') && typeof condition === 'object' && condition !== null && !Array.isArray(condition) && !(condition instanceof Date)) {
        const subKeys = Object.keys(condition);
        if (subKeys.every((sk) => sk in record)) {
          if (!matchesWhere(record, condition)) return false;
          continue;
        }
      }

      // Relation filter: postAccounts: { some: { platform: ... } }
      if (key === 'postAccounts' && typeof condition === 'object' && condition !== null && 'some' in condition) {
        const related = store.postAccount.filter((pa) => pa.postId === record.id);
        if (!related.some((pa) => matchesWhere(pa, condition.some))) return false;
        continue;
      }

      const val = record[key];
      if (condition !== null && typeof condition === 'object' && !Array.isArray(condition) && !(condition instanceof Date)) {
        if ('in' in condition && Array.isArray(condition.in)) {
          if (!condition.in.includes(val)) return false;
        }
        if ('lte' in condition) {
          const cmp = condition.lte instanceof Date ? condition.lte.getTime() : new Date(condition.lte).getTime();
          const cur = val instanceof Date ? val.getTime() : new Date(val).getTime();
          if (isNaN(cur) || cur > cmp) return false;
        }
        if ('gte' in condition) {
          const cmp = condition.gte instanceof Date ? condition.gte.getTime() : new Date(condition.gte).getTime();
          const cur = val instanceof Date ? val.getTime() : new Date(val).getTime();
          if (isNaN(cur) || cur < cmp) return false;
        }
        if ('contains' in condition) {
          if (!String(val || '').toLowerCase().includes(String(condition.contains).toLowerCase())) return false;
        }
      } else {
        if (val !== condition) return false;
      }
    }
    return true;
  };

  const hydrate = (model: string, record: any, include?: Record<string, any>, select?: Record<string, boolean>) => {
    if (!record) return null;
    const copy: Record<string, any> = { ...record };

    if (include) {
      if (model === 'post') {
        if (include.postAccounts) {
          const pas = store.postAccount.filter((pa) => pa.postId === copy.id);
          const nestedInclude = typeof include.postAccounts === 'object' ? include.postAccounts.include : undefined;
          copy.postAccounts = pas.map((pa) => hydrate('postAccount', pa, nestedInclude));
        }
        if (include.analytics) {
          copy.analytics = store.analytics.filter((a) => a.postId === copy.id).map((a) => ({ ...a }));
        }
        if (include.jobs) {
          copy.jobs = store.job.filter((j) => j.postId === copy.id).map((j) => ({ ...j }));
        }
        if (include.user) {
          const u = store.user.find((u) => u.id === copy.userId);
          copy.user = u ? { ...u } : null;
        }
      } else if (model === 'postAccount') {
        if (include.account) {
          const acc = store.account.find((a) => a.id === copy.accountId);
          copy.account = acc ? { ...acc } : null;
        }
      } else if (model === 'job') {
        if (include.post) {
          const p = store.post.find((p) => p.id === copy.postId);
          copy.post = p ? { ...p } : null;
        }
      } else if (model === 'campaign') {
        if (include.posts) {
          copy.posts = store.post.filter((p) => p.campaignId === copy.id).map((p) => ({ ...p }));
        }
      }
    }

    if (select) {
      const selected: Record<string, any> = {};
      for (const [k, v] of Object.entries(select)) {
        if (v) selected[k] = copy[k];
      }
      return selected;
    }

    return copy;
  };

  const sortRecords = (records: any[], orderBy?: any) => {
    if (!orderBy) return records;
    const rules = Array.isArray(orderBy) ? orderBy : [orderBy];
    return [...records].sort((a, b) => {
      for (const rule of rules) {
        const [field, dir] = Object.entries(rule)[0] as [string, 'asc' | 'desc'];
        const av = a[field];
        const bv = b[field];
        if (av === bv) continue;
        if (av == null) return 1;
        if (bv == null) return -1;
        const aTime = av instanceof Date ? av.getTime() : av;
        const bTime = bv instanceof Date ? bv.getTime() : bv;
        if (aTime < bTime) return dir === 'asc' ? -1 : 1;
        if (aTime > bTime) return dir === 'asc' ? 1 : -1;
      }
      return 0;
    });
  };

  const applyUpdateData = (record: any, data: Record<string, any>) => {
    const updated = { ...record, updatedAt: new Date() };
    for (const [k, v] of Object.entries(data)) {
      if (v && typeof v === 'object' && !Array.isArray(v) && !(v instanceof Date) && 'increment' in v) {
        updated[k] = (Number(updated[k]) || 0) + Number(v.increment);
      } else {
        updated[k] = v;
      }
    }
    return updated;
  };

  const makeModelOps = (rawModel: string) => {
    const model = normalizeModel(rawModel);
    return {
      findMany: async (args: any = {}) => {
        let rows = store[model].filter((r) => matchesWhere(r, args.where));
        rows = sortRecords(rows, args.orderBy);
        if (typeof args.take === 'number') rows = rows.slice(0, args.take);
        return rows.map((r) => hydrate(model, r, args.include, args.select));
      },
      findFirst: async (args: any = {}) => {
        const rows = sortRecords(store[model].filter((r) => matchesWhere(r, args.where)), args.orderBy);
        return rows[0] ? hydrate(model, rows[0], args.include, args.select) : null;
      },
      findUnique: async (args: any = {}) => {
        const found = store[model].find((r) => matchesWhere(r, args.where));
        return found ? hydrate(model, found, args.include, args.select) : null;
      },
      create: async (args: any = {}) => {
        const rawData = { ...(args.data || {}) };
        const nestedPostAccounts = rawData.postAccounts?.create;
        const nestedJobs = rawData.jobs?.create;
        delete rawData.postAccounts;
        delete rawData.jobs;

        const record = applyDefaults(model, rawData);
        store[model].push(record);

        if (model === 'post' && Array.isArray(nestedPostAccounts)) {
          for (const pa of nestedPostAccounts) {
            store.postAccount.push(applyDefaults('postAccount', { ...pa, postId: record.id }));
          }
        }
        if (model === 'post' && nestedJobs) {
          const jobItems = Array.isArray(nestedJobs) ? nestedJobs : [nestedJobs];
          for (const j of jobItems) {
            store.job.push(applyDefaults('job', { ...j, postId: record.id }));
          }
        }

        return hydrate(model, record, args.include, args.select);
      },
      update: async (args: any = {}) => {
        const idx = store[model].findIndex((r) => matchesWhere(r, args.where));
        if (idx === -1) throw new Error(`${model} record not found`);
        store[model][idx] = applyUpdateData(store[model][idx], args.data || {});
        return hydrate(model, store[model][idx], args.include, args.select);
      },
      updateMany: async (args: any = {}) => {
        let count = 0;
        store[model] = store[model].map((r) => {
          if (matchesWhere(r, args.where)) {
            count++;
            return applyUpdateData(r, args.data || {});
          }
          return r;
        });
        return { count };
      },
      upsert: async (args: any = {}) => {
        const idx = store[model].findIndex((r) => matchesWhere(r, args.where));
        if (idx !== -1) {
          store[model][idx] = applyUpdateData(store[model][idx], args.update || {});
          return hydrate(model, store[model][idx], args.include, args.select);
        }
        const record = applyDefaults(model, args.create || {});
        store[model].push(record);
        return hydrate(model, record, args.include, args.select);
      },
      delete: async (args: any = {}) => {
        const idx = store[model].findIndex((r) => matchesWhere(r, args.where));
        if (idx === -1) throw new Error(`${model} record not found`);
        const [removed] = store[model].splice(idx, 1);

        if (model === 'post') {
          store.postAccount = store.postAccount.filter((pa) => pa.postId !== removed.id);
          store.job = store.job.filter((j) => j.postId !== removed.id);
          store.analytics = store.analytics.filter((a) => a.postId !== removed.id);
        } else if (model === 'account') {
          store.postAccount = store.postAccount.filter((pa) => pa.accountId !== removed.id);
        } else if (model === 'campaign') {
          store.post = store.post.map((p) => (p.campaignId === removed.id ? { ...p, campaignId: null } : p));
        }
        return removed;
      },
      deleteMany: async (args: any = {}) => {
        const before = store[model].length;
        store[model] = store[model].filter((r) => !matchesWhere(r, args.where));
        return { count: before - store[model].length };
      },
      count: async (args: any = {}) => {
        return store[model].filter((r) => matchesWhere(r, args.where)).length;
      },
    };
  };

  return new Proxy(
    {
      $on: () => {},
      $connect: async () => {},
      $disconnect: async () => {},
    },
    {
      get(target, prop: string) {
        if (prop in target) return (target as any)[prop];
        return makeModelOps(prop);
      },
    }
  );
}

let prismaInstance: any = global.prisma;

if (!prismaInstance) {
  const hasDatabaseUrl = Boolean(process.env.DATABASE_URL && process.env.DATABASE_URL.trim());
  if (hasDatabaseUrl) {
    try {
      // eslint-disable-next-line @typescript-eslint/no-var-requires
      const { PrismaClient } = require('@prisma/client');
      prismaInstance = new PrismaClient({
        log: [
          { emit: 'event', level: 'query' },
          { emit: 'event', level: 'error' },
          { emit: 'event', level: 'info' },
          { emit: 'event', level: 'warn' },
        ],
      });
      prismaInstance.$on('error', (e: any) => {
        logger.error('Prisma Error: %s', e.message);
      });
    } catch (err: any) {
      logger.warn('[AI Studio] PrismaClient unavailable (%s) — using in-memory store', err.message);
      prismaInstance = createInMemoryPrisma();
    }
  } else {
    logger.warn('[AI Studio] DATABASE_URL not configured — using in-memory store');
    prismaInstance = createInMemoryPrisma();
  }
}

if (process.env.NODE_ENV !== 'production') {
  global.prisma = prismaInstance;
}

export const prisma: any = prismaInstance;
