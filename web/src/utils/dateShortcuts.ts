/**
 * el-date-picker (type="daterange") 共用快捷项：今天 / 本周 / 本月 / 近三个月。
 * 用法：<el-date-picker type="daterange" :shortcuts="dateRangeShortcuts" ... />
 */
export const dateRangeShortcuts = [
  {
    text: '今天',
    value: () => {
      const d = new Date()
      return [d, d] as [Date, Date]
    },
  },
  {
    text: '本周',
    value: () => {
      const end = new Date()
      const start = new Date()
      // 周一为一周起点
      start.setDate(start.getDate() - ((start.getDay() + 6) % 7))
      return [start, end] as [Date, Date]
    },
  },
  {
    text: '本月',
    value: () => {
      const end = new Date()
      const start = new Date(end.getFullYear(), end.getMonth(), 1)
      return [start, end] as [Date, Date]
    },
  },
  {
    text: '近三个月',
    value: () => {
      const end = new Date()
      const start = new Date()
      start.setMonth(start.getMonth() - 3)
      return [start, end] as [Date, Date]
    },
  },
]
