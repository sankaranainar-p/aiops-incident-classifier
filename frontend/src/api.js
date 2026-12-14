import axios from 'axios'

const baseURL = import.meta.env.VITE_API_BASE_URL || '/api'
const api = axios.create({ baseURL })

export const getApiBaseUrl = () => baseURL
export const getHealth     = ()            => api.get('/health')
export const getStats      = ()            => api.get('/stats')
export const getIncidents  = (limit = 50)  => api.get(`/incidents?limit=${limit}`)
export const classify      = (payload)     => api.post('/classify', payload)
