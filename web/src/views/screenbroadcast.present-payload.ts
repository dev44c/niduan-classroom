import type { StudentPresentPayload } from '@/api/screenbroadcast'
import {
  profileDimensions,
  qualityToBitrateKbps,
  sourceStreamMode,
  type BroadcastProfile,
} from './screenbroadcast.profile'

export interface StudentPresentPayloadInput {
  sourceDeviceId: string
  targetDeviceIds: string[]
  notifySource: boolean
  sourceLabel: string
  profile: BroadcastProfile
}

export function buildStudentPresentPayload(
  input: StudentPresentPayloadInput,
): StudentPresentPayload {
  const dimensions = profileDimensions(input.profile)
  return {
    source_device_id: input.sourceDeviceId,
    source_stream_mode: sourceStreamMode(input.profile),
    target_device_ids: input.targetDeviceIds,
    notify_source: input.notifySource,
    fps: input.profile.fps,
    quality: input.profile.quality,
    max_width: dimensions.width,
    max_height: dimensions.height,
    bitrate_kbps: qualityToBitrateKbps(input.profile),
    mode: input.profile.mode,
    lock_input: input.profile.lockInput,
    source_label: input.sourceLabel,
  }
}
