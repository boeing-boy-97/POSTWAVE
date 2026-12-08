import { SocialPlatformAdapter, PublishOptions, PublishResult, publishUnavailable } from './baseAdapter';
import { logger } from '../../utils/logger';

export class PinterestAdapter implements SocialPlatformAdapter {
  readonly platformName = 'PINTEREST';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (!options?.mediaUrl) {
      return { valid: false, error: 'Pinterest API requires an image URL to create a Pin.' };
    }
    if (content.length > 500) {
      return { valid: false, error: 'Pinterest pin description exceeds 500 characters limit.' };
    }
    return { valid: true };
  }

  async publish(accessToken: string, platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }

    logger.warn('Pinterest publish requested for %s but Pinterest is not implemented', platformAccountId);
    return publishUnavailable('PINTEREST', 'Pinterest is outside the v1 platform scope');
  }
}

export const pinterestAdapter = new PinterestAdapter();
