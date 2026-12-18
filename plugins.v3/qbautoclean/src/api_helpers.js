/**
 * MoviePilot v3 插件 API 响应解包与配置持久化封装（兼容宿主返回壳层与回读校验）。
 */

export function unwrapApiResponse(response) {
  if (response && typeof response === 'object' && 'success' in response && response.data && typeof response.data === 'object') {
    const inner = response.data
    if (inner.msg === undefined && response.message) {
      return { ...inner, msg: response.message }
    }
    return inner
  }
  return response || {}
}

function responseFailure(response, result, fallback) {
  if (response?.success === false || result?.success === false) {
    return result?.msg || response?.message || fallback
  }
  if (result && Object.prototype.hasOwnProperty.call(result, 'code') && Number(result.code) !== 0) {
    return result.msg || result.message || response?.message || fallback
  }
  return ''
}

export function extractConfigData(response) {
  let result = unwrapApiResponse(response)
  const failure = responseFailure(response, result, '读取插件配置失败')
  if (failure) throw new Error(failure)

  if (result && Object.prototype.hasOwnProperty.call(result, 'code')) {
    result = result.data
  }
  if (
    result &&
    typeof result === 'object' &&
    !Array.isArray(result) &&
    Object.prototype.hasOwnProperty.call(result, 'success') &&
    Object.prototype.hasOwnProperty.call(result, 'data')
  ) {
    if (result.success === false) throw new Error(result.message || '读取插件配置失败')
    result = result.data
  }

  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new Error('MoviePilot 未返回有效配置对象')
  }
  return result
}

export async function readPluginConfig(api) {
  if (!api || typeof api.get !== 'function') {
    throw new Error('MoviePilot 配置读取接口不可用')
  }
  return extractConfigData(await api.get('plugin/QBAutoClean'))
}

export async function savePluginConfig(api, payload) {
  if (!api || typeof api.put !== 'function') {
    throw new Error('MoviePilot 配置保存接口不可用')
  }
  const response = await api.put('plugin/QBAutoClean', payload)
  const result = unwrapApiResponse(response)
  const failure = responseFailure(response, result, '配置保存失败')
  if (failure) throw new Error(failure)
  return await readPluginConfig(api)
}

export async function fetchPluginStatus(api) {
  if (!api || typeof api.get !== 'function') {
    throw new Error('MoviePilot 接口不可用')
  }
  const response = await api.get('plugin/QBAutoClean/status')
  const result = unwrapApiResponse(response)
  const failure = responseFailure(response, result, '读取运行状态失败')
  if (failure) throw new Error(failure)
  return result.data || result
}

export async function postPluginAction(api, actionPath) {
  if (!api || typeof api.post !== 'function') {
    throw new Error('MoviePilot 操作接口不可用')
  }
  const response = await api.post(`plugin/QBAutoClean/${actionPath}`, {})
  const result = unwrapApiResponse(response)
  const failure = responseFailure(response, result, '操作执行失败')
  if (failure) throw new Error(failure)
  return result
}
