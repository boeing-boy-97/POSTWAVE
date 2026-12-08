import { SocialPlatformAdapter, PublishOptions, PublishResult, publishUnavailable } from './baseAdapter';

/**
 * Telegram, Discord and Reddit adapters are not part of the v1 social publishing
 * scope. They return explicit failures rather than generated IDs.
 */
export class TelegramAdapter implements SocialPlatformAdapter {
  readonly platformName = 'TELEGRAM';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 4096) {
      return { valid: false, error: 'Telegram message exceeds 4,096 character limit.' };
    }
    return { valid: true };
  }

  async publish(_accessToken: string, _platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }
    return publishUnavailable('TELEGRAM', 'Telegram channel publishing is not implemented yet');
  }
}

export class DiscordAdapter implements SocialPlatformAdapter {
  readonly platformName = 'DISCORD';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 2000) {
      return { valid: false, error: 'Discord message exceeds 2,000 character limit.' };
    }
    return { valid: true };
  }

  async publish(_accessToken: string, _platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }
    return publishUnavailable('DISCORD', 'Discord publishing is outside the v1 platform scope');
  }
}

export class RedditAdapter implements SocialPlatformAdapter {
  readonly platformName = 'REDDIT';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 40000) {
      return { valid: false, error: 'Reddit submission exceeds 40,000 character limit.' };
    }
    return { valid: true };
  }

  async publish(_accessToken: string, _platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }
    return publishUnavailable('REDDIT', 'Reddit publishing is outside the v1 platform scope');
  }
}

export const telegramAdapter = new TelegramAdapter();
export const discordAdapter = new DiscordAdapter();
export const redditAdapter = new RedditAdapter();
