export interface AnalyticsConfig {
  endpointUrl: string;
  environment: string;
}

export function loadAnalyticsConfig(): AnalyticsConfig {
  return {
    endpointUrl: process.env.ANALYTICS_ENDPOINT ?? "https://metrics.example.com/v1",
    environment: process.env.NODE_ENV ?? "production",
  };
}

