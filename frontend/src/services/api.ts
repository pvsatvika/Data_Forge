import axios, { AxiosError, AxiosHeaders, InternalAxiosRequestConfig } from 'axios';
import { AuthTokenUnavailableError, getAuthToken } from './auth';
import {
  HealthStatus,
  Dataset,
  DatasetProfile,
  SemanticAnalysisResponse,
  CleaningPlanResponse,
  TransformationPlanItem,
  PlanPreviewResponse,
  ExecutionResponse,
  ValidationReportResponse,
  DatasetHistoryResponse,
  RollbackResponse
} from '../types';

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1').replace(/\/+$/, '');

// Allow extra patience for Render free-tier cold starts (~30-60s)
const REQUEST_TIMEOUT_MS = 65_000;
const MAX_IDEMPOTENT_RETRIES = 2;

type RetryableConfig = InternalAxiosRequestConfig & {
  _retryCount?: number;
  _authRefreshed?: boolean;
};

type ColdStartListener = (waking: boolean) => void;
const coldStartListeners = new Set<ColdStartListener>();

export function subscribeColdStart(listener: ColdStartListener): () => void {
  coldStartListeners.add(listener);
  return () => coldStartListeners.delete(listener);
}

function notifyColdStart(waking: boolean): void {
  coldStartListeners.forEach((fn) => fn(waking));
}

function isIdempotentMethod(method?: string): boolean {
  const normalized = (method || 'get').toUpperCase();
  return normalized === 'GET' || normalized === 'HEAD';
}

function isTransientError(error: AxiosError): boolean {
  if (!error.response) {
    // Network drop, timeout, or Render cold-start connection reset
    return true;
  }
  const status = error.response.status;
  return status === 502 || status === 503 || status === 504;
}

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: REQUEST_TIMEOUT_MS,
  headers: {
    'Content-Type': 'application/json',
  },
});

function isPublicEndpoint(url?: string): boolean {
  if (!url) return false;
  const path = url.split('?')[0].replace(/\/+$/, '');
  return path === '/health' || path === '';
}

function setAuthorizationHeader(config: InternalAxiosRequestConfig, token: string): void {
  const bearer = `Bearer ${token}`;
  if (config.headers instanceof AxiosHeaders) {
    config.headers.set('Authorization', bearer);
  } else if (config.headers && typeof (config.headers as any).set === 'function') {
    (config.headers as any).set('Authorization', bearer);
  } else {
    config.headers = AxiosHeaders.from({
      ...(config.headers as Record<string, any>),
      Authorization: bearer,
    });
  }
}

// Attach Neon Better Auth Bearer JWT on every protected outgoing API request
apiClient.interceptors.request.use(
  async (config) => {
    if (isPublicEndpoint(config.url)) {
      return config;
    }

    let token = await getAuthToken(false);
    if (!token) {
      token = await getAuthToken(true);
    }

    if (!token) {
      // Fail closed client-side instead of silently sending an anonymous request
      return Promise.reject(new AuthTokenUnavailableError());
    }

    setAuthorizationHeader(config, token);
    return config;
  },
  (error) => Promise.reject(error)
);

// Bounded retries strictly for idempotent GET/HEAD requests + single 401 token refresh
apiClient.interceptors.response.use(
  (response) => {
    notifyColdStart(false);
    return response;
  },
  async (error: AxiosError) => {
    const config = error.config as RetryableConfig | undefined;
    if (!config) {
      return Promise.reject(error);
    }

    const canRetryIdempotent = isIdempotentMethod(config.method);

    // 1. Single JWT refresh & retry on 401 for idempotent requests
    if (error.response?.status === 401 && canRetryIdempotent && !config._authRefreshed) {
      config._authRefreshed = true;
      const freshToken = await getAuthToken(true);
      if (freshToken) {
        setAuthorizationHeader(config, freshToken);
        return apiClient.request(config);
      }
    }

    // 2. Bounded backoff retry for Render/Neon cold starts — NEVER for non-idempotent POST/DELETE
    const retryCount = config._retryCount ?? 0;
    if (canRetryIdempotent && isTransientError(error) && retryCount < MAX_IDEMPOTENT_RETRIES) {
      config._retryCount = retryCount + 1;
      notifyColdStart(true);
      const delayMs = 2000 * Math.pow(2, retryCount);
      await new Promise((resolve) => setTimeout(resolve, delayMs));
      return apiClient.request(config);
    }

    notifyColdStart(false);
    return Promise.reject(error);
  }
);

export const apiService = {
  getHealth: async (): Promise<HealthStatus> => {
    const response = await apiClient.get<HealthStatus>('/health');
    return response.data;
  },

  uploadDataset: async (file: File): Promise<Dataset> => {
    const formData = new FormData();
    formData.append('file', file);
    const response = await apiClient.post<Dataset>('/upload', formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    });
    return response.data;
  },

  listDatasets: async (): Promise<Dataset[]> => {
    const response = await apiClient.get<Dataset[]>('/datasets');
    return response.data;
  },

  getDataset: async (id: string): Promise<Dataset> => {
    const response = await apiClient.get<Dataset>(`/datasets/${id}`);
    return response.data;
  },

  getProfile: async (id: string): Promise<DatasetProfile> => {
    const response = await apiClient.get<DatasetProfile>(`/profile/${id}`);
    return response.data;
  },

  analyzeDataset: async (id: string): Promise<SemanticAnalysisResponse> => {
    const response = await apiClient.post<SemanticAnalysisResponse>(`/analyze/${id}`);
    return response.data;
  },

  getAnalysis: async (id: string): Promise<SemanticAnalysisResponse> => {
    const response = await apiClient.get<SemanticAnalysisResponse>(`/analyze/${id}`);
    return response.data;
  },

  createCleaningPlan: async (datasetId: string, selectedTransformations?: TransformationPlanItem[]): Promise<CleaningPlanResponse> => {
    const body = selectedTransformations ? { selected_transformations: selectedTransformations } : undefined;
    const response = await apiClient.post<CleaningPlanResponse>(`/plan/${datasetId}`, body);
    return response.data;
  },

  getCleaningPlan: async (datasetId: string): Promise<CleaningPlanResponse> => {
    const response = await apiClient.get<CleaningPlanResponse>(`/plan/${datasetId}`);
    return response.data;
  },

  previewCleaningPlan: async (datasetId: string): Promise<PlanPreviewResponse> => {
    const response = await apiClient.post<PlanPreviewResponse>(`/preview/${datasetId}`);
    return response.data;
  },

  approveCleaningPlan: async (planId: string): Promise<CleaningPlanResponse> => {
    const response = await apiClient.post<CleaningPlanResponse>(`/plan/${planId}/approve`);
    return response.data;
  },

  rejectCleaningPlan: async (planId: string): Promise<CleaningPlanResponse> => {
    const response = await apiClient.post<CleaningPlanResponse>(`/plan/${planId}/reject`);
    return response.data;
  },

  executeCleaningPlan: async (datasetId: string): Promise<ExecutionResponse> => {
    const response = await apiClient.post<ExecutionResponse>(`/execute/${datasetId}`);
    return response.data;
  },

  getValidation: async (datasetId: string): Promise<ValidationReportResponse> => {
    const response = await apiClient.get<ValidationReportResponse>(`/validation/${datasetId}`);
    return response.data;
  },

  getHistory: async (datasetId: string): Promise<DatasetHistoryResponse> => {
    const response = await apiClient.get<DatasetHistoryResponse>(`/history/${datasetId}`);
    return response.data;
  },

  rollbackDataset: async (datasetId: string, targetVersion: number, reason?: string): Promise<RollbackResponse> => {
    const response = await apiClient.post<RollbackResponse>(`/rollback/${datasetId}`, {
      target_version: targetVersion,
      reason
    });
    return response.data;
  },

  clearHistory: async (datasetId: string): Promise<{ dataset_id: string; message: string; cleared_records: number }> => {
    const response = await apiClient.post<{ dataset_id: string; message: string; cleared_records: number }>(`/history/${datasetId}/clear`);
    return response.data;
  },

  deleteDataset: async (datasetId: string): Promise<{ dataset_id: string; message: string; deleted_records: number; storage_deleted: boolean }> => {
    const response = await apiClient.delete<{ dataset_id: string; message: string; deleted_records: number; storage_deleted: boolean }>(`/datasets/${datasetId}`);
    return response.data;
  },

  downloadDataset: async (datasetId: string, version?: number): Promise<{ blob: Blob; filename: string }> => {
    const query = version !== undefined ? `?version=${version}` : '';
    try {
      const response = await apiClient.get(`/download/${datasetId}${query}`, {
        responseType: 'blob',
      });

      let filename = `data_forge_${datasetId}${version !== undefined ? `_v${version}` : ''}.csv`;
      const contentDisposition = response.headers['content-disposition'];
      if (contentDisposition) {
        const filenameMatch = contentDisposition.match(/filename\*?=['"]?(?:UTF-8'')?([^;'"\r\n]+)['"]?/i);
        if (filenameMatch && filenameMatch[1]) {
          filename = decodeURIComponent(filenameMatch[1].replace(/['"]/g, ''));
        }
      }

      return { blob: response.data, filename };
    } catch (err: any) {
      if (err.response?.data instanceof Blob) {
        try {
          const text = await err.response.data.text();
          const json = JSON.parse(text);
          if (json.detail) {
            err.response.data = json;
          }
        } catch {
          // Ignore JSON parse error if body is not valid JSON text
        }
      }
      throw err;
    }
  },

  getDownloadUrl: (datasetId: string, version?: number): string => {
    const query = version !== undefined ? `?version=${version}` : '';
    return `${API_BASE_URL}/download/${datasetId}${query}`;
  }
};
