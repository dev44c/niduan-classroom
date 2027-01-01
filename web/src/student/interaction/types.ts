export type InteractionType =
  | 'rollcall'
  | 'quick_answer'
  | 'poll'
  | 'poll_results'
  | 'random_pick'
  | 'quick_quiz'
  | 'quick_quiz_results'
  | 'number_bomb'
  | 'checkin'
  | 'checkout'

export type CheckinMode = 'none' | 'password' | 'passcode' | 'gesture'
export type CheckoutMode = 'button' | 'password' | 'passcode' | 'gesture'

export type QuizQuestionType = 'single' | 'multiple' | 'judge'

export interface PickPerson {
  id: string
  name: string
  avatar_resource_id?: string
}

export interface QuizInlineSegment {
  t: 'text' | 'img'
  v?: string
  resource_id?: string
}

export interface QuizOption {
  text: string
  images?: string[]
  content?: QuizInlineSegment[]
}

export interface NumberBombPlayer {
  id: string
  name: string
  avatar_resource_id?: string
  picked_in_round?: boolean
}

export interface NumberBombMove {
  turn_no: number
  round_no: number
  device_id: string
  name: string
  number: number
  result: 'safe' | 'boom'
  low_before: number
  high_before: number
  low_after: number
  high_after: number
  auto?: boolean
  auto_reason?: string
  created_at?: string
}

export interface InteractionSessionPayload {
  generation: number
  session_id: number
  session_type: InteractionType
  title?: string
  question?: string
  expires_at?: string
  remaining_ms?: number | null
  auto_close_sec?: number
  allow_close?: boolean
  ended?: boolean
  responded?: boolean

  // poll & poll_results
  options?: string[]
  poll_counts?: number[]
  response_count?: number
  target_count?: number
  closed_at?: string
  status?: string

  // random_pick
  candidates?: PickPerson[]
  picked?: PickPerson[]
  i_am_picked?: boolean
  draw_no?: number
  draw_id?: string
  sync_reveal?: boolean
  skip_animation?: boolean
  initial_revealed_count?: number

  // quick_quiz & quick_quiz_results
  question_type?: QuizQuestionType
  stem?: string
  stem_images?: string[]
  quiz_options?: QuizOption[]
  correct_answer?: number[]
  my_selected?: number[]
  my_correct?: boolean
  analysis?: string
  accuracy?: number
  correct_count?: number

  // checkin & checkout
  class_name?: string
  require_password?: boolean
  checkin_mode?: CheckinMode
  started_at?: string
  late_after_min?: number
  force_fullscreen?: boolean
  force_topmost_interval_sec?: number
  has_emergency_unlock?: boolean
  checkout_mode?: CheckoutMode
  student_id?: string
  student_name?: string

  // number_bomb
  min_val?: number
  max_val?: number
  current_low?: number
  current_high?: number
  choices_count?: number
  round_no?: number
  turn_no?: number
  turn_order?: string[]
  current_device_id?: string
  current_name?: string
  current_avatar_resource_id?: string
  my_device_id?: string
  is_my_turn?: boolean
  current_choices?: number[]
  turn_timeout_sec?: number
  turn_expires_at?: string
  turn_remaining_ms?: number | null
  current_player_offline?: boolean
  players?: NumberBombPlayer[]
  moves?: NumberBombMove[]
  last_move?: NumberBombMove | null
  danger_level?: 'normal' | 'warning' | 'critical' | 'final'
  is_final_trap?: boolean
  enable_effects?: boolean
  exploded?: boolean
  exploded_device_id?: string
  exploded_name?: string
  exploded_number?: number | null
  bomb?: number | null
}

export interface PopupForceCancelEvent {
  session_id?: number
  allow_close?: boolean
  reason?: string
}

export interface PopupCloseEvent {
  session_id?: number
  reason?: string
  session_type?: string
  origin?: string
}

export interface PopupRevealPickEvent {
  session_id?: number
  draw_no?: number
  draw_id?: string
  revealed_count?: number
}

export interface PopupNumberBombUpdateEvent extends Partial<InteractionSessionPayload> {
  session_id: number
}

export interface PopupUpdateMetaEvent {
  session_id?: number
  title?: string
  class_name?: string
  expires_at?: string
  remaining_ms?: number | null
  checkin_mode?: CheckinMode
  require_password?: boolean
}

export interface SubmitReply {
  ok: boolean
  error?: string
  message?: string
  detail?: string
  is_winner?: boolean
  rank?: number
  already_responded?: boolean
  student_name?: string
  is_late?: boolean
  checked_out_at?: string
  allow_close?: boolean
  auto_close_sec?: number
}
