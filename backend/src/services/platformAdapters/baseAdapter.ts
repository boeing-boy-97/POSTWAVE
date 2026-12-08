export interface PublishOptions {
  mediaUrl?: string;
  mediaType?: 'image' | 'video' | 'carousel' | 'text';
  customTitle?: string;
  isDraft?: boolean;
}

export interface PublishResult {
  success: boolean;
  platformPostId?: string;
  error?: string;
  rawResponse?: any;
}

export interface SocialPlatformAdapter {
  readonly platformName: string;
  publish(
    accessToken: string,
    platformAccountId: string,
    content: string,
    options?: PublishOptions
  ): Promise<PublishResult>;
  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string };
}

/**
 * Explicit "not available" result. Used wherever a real provider call is not
 * possible yet. Never return a success or a generated post ID from this path.
 */
export function publishUnavailable(platform: string, reason: string): PublishResult {
  return {
    success: false,
    error: `${platform} publishing is not available: ${reason}`,
  };
}
