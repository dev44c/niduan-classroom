import { useDevicesStore } from '@/stores/devices'
import { deviceDisplayName, deviceNameWithId } from '@/api/devices'

/**
 * 把"裸的 device_id 字符串"解析成规范化设备标签。
 *
 * 用于只拿到 device_id(没有完整设备对象)的展示场景：审计日志、
 * 文件分发结果表、考试监考表等。会从 devices store 里查出该设备的
 * 计算机名 / 签到学生名，套用与 deviceDisplayName 相同的格式：
 *   - 签到绑定 → 学生姓名(计算机名·设备id)
 *   - 否则     → 计算机名(设备id)
 * 设备不在 store 里(离线/已删除)时回退为原始 id，绝不丢失信息。
 */
export function useDeviceLabel() {
  const store = useDevicesStore()

  function deviceById(id: string) {
    const did = String(id || '')
    return store.devices.find((d) => d.id === did)
  }

  /** 完整规范标签(含签到学生名)，查不到设备时回退为原始 id。 */
  function labelFor(id: string): string {
    const did = String(id || '')
    const d = deviceById(did)
    return d ? deviceDisplayName(d) : did
  }

  /** 计算机名(设备id)，不含学生名；查不到设备时回退为原始 id。 */
  function nameWithIdFor(id: string): string {
    const did = String(id || '')
    const d = deviceById(did)
    return d ? deviceNameWithId(d) : did
  }

  return { labelFor, nameWithIdFor, deviceById }
}
