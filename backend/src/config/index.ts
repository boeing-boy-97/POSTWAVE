import dotenv from 'dotenv';
import crypto from 'crypto';

dotenv.config();

/**
 * Secrets have no hardcoded fallback values. In test mode, missing/short secrets
 * fail fast; in runtime environments without configured env vars, an ephemeral
 * per-process secret is generated so the server can boot safely.
 */
function requireSecret(name: string): string {
  const value = process.env[name] || '';
  if (value.length >= 32) {
    return value;
  }
  if (process.env.NODE_ENV === 'test') {
    throw new Error(`${name} must be set to a random value of at least 32 characters. Refusing to start.`);
  }
  const generated = crypto.randomBytes(32).toString('hex');
  process.env[name] = generated;
  console.warn(`[AI Studio] ${name} not set — generated ephemeral runtime secret for this session.`);
  return generated;
}

export const config = {
  env: process.env.NODE_ENV || 'development',
  port: parseInt(process.env.PORT || '3000', 10),
  frontendUrl: process.env.FRONTEND_URL || 'http://localhost:3000',
  apiUrl: process.env.API_URL || 'http://localhost:3000',

  // Authentication & Security
  jwt: {
    secret: requireSecret('JWT_SECRET'),
    expiresIn: process.env.JWT_EXPIRES_IN || '7d',
  },
  encryptionKey: requireSecret('ENCRYPTION_KEY'),

  // Social Integrations
  instagram: {
    appId: process.env.INSTAGRAM_APP_ID || '',
    appSecret: process.env.INSTAGRAM_APP_SECRET || '',
    redirectUri: process.env.INSTAGRAM_REDIRECT_URI || 'http://localhost:3000/api/auth/instagram/callback',
  },
  linkedin: {
    clientId: process.env.LINKEDIN_CLIENT_ID || '',
    clientSecret: process.env.LINKEDIN_CLIENT_SECRET || '',
    redirectUri: process.env.LINKEDIN_REDIRECT_URI || 'http://localhost:3000/api/auth/linkedin/callback',
  },

  // AI
  ai: {
    openaiApiKey: process.env.OPENAI_API_KEY || '',
    model: process.env.AI_MODEL || 'gpt-4o-mini',
    maxTokens: parseInt(process.env.AI_MAX_TOKENS || '800', 10),
  },

  // Media Storage (Cloudinary)
  cloudinary: {
    cloudName: process.env.CLOUDINARY_CLOUD_NAME || '',
    apiKey: process.env.CLOUDINARY_API_KEY || '',
    apiSecret: process.env.CLOUDINARY_API_SECRET || '',
  },
};
