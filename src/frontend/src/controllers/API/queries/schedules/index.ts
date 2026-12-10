import type { UseMutationResult, UseQueryResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export interface ScheduleRun {
  id: string;
  state: string;
  attempt: number;
  session_id: string | null;
  job_id: string | null;
  error: string | null;
  manual: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface Schedule {
  id: string;
  flow_id: string;
  flow_name: string;
  agent_name: string | null;
  agent_picture: string | null;
  name: string;
  cron: string;
  timezone: string;
  input_value: string;
  enabled: boolean;
  state: string;
  next_fire_at: string | null;
  last_fired_at: string | null;
  last_error: string | null;
  created_at: string | null;
  last_run: ScheduleRun | null;
}

export interface ScheduleInput {
  flow_id: string;
  cron: string;
  timezone: string;
  input_value: string;
  name?: string;
  enabled?: boolean;
}

export const SCHEDULES_QUERY_KEY = ["useGetSchedules"];

const url = (...parts: string[]) => [getURL("SCHEDULES"), ...parts].join("/");

export function useGetSchedules(): UseQueryResult<Schedule[]> {
  const { query } = UseRequestProcessor();
  return query(
    SCHEDULES_QUERY_KEY,
    async () => (await api.get<Schedule[]>(url())).data,
    // Next-run and last-run times move on their own; keep the list fresh.
    { refetchInterval: 30_000, refetchOnWindowFocus: true },
  ) as UseQueryResult<Schedule[]>;
}

export function useGetScheduleRuns(
  scheduleId: string | undefined,
): UseQueryResult<ScheduleRun[]> {
  const { query } = UseRequestProcessor();
  return query(
    ["useGetScheduleRuns", scheduleId],
    async () =>
      (await api.get<ScheduleRun[]>(url(scheduleId ?? "", "runs"))).data,
    { enabled: !!scheduleId, refetchInterval: 10_000 },
  ) as UseQueryResult<ScheduleRun[]>;
}

function useScheduleMutation<TVariables, TData>(
  key: string,
  fn: (variables: TVariables) => Promise<TData>,
): UseMutationResult<TData, unknown, TVariables> {
  const { mutate, queryClient } = UseRequestProcessor();
  return mutate([key], fn, {
    retry: false,
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: SCHEDULES_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: ["useGetScheduleRuns"] });
    },
  }) as UseMutationResult<TData, unknown, TVariables>;
}

export const useCreateSchedule = () =>
  useScheduleMutation<ScheduleInput, Schedule>(
    "useCreateSchedule",
    async (input) => (await api.post<Schedule>(url(), input)).data,
  );

export const useUpdateSchedule = () =>
  useScheduleMutation<
    { id: string; changes: Partial<Omit<ScheduleInput, "flow_id">> },
    Schedule
  >(
    "useUpdateSchedule",
    async ({ id, changes }) =>
      (await api.patch<Schedule>(url(id), changes)).data,
  );

export const useDeleteSchedule = () =>
  useScheduleMutation<string, void>("useDeleteSchedule", async (id) => {
    await api.delete(url(id));
  });

export const useRunScheduleNow = () =>
  useScheduleMutation<string, ScheduleRun>(
    "useRunScheduleNow",
    async (id) => (await api.post<ScheduleRun>(url(id, "run"))).data,
  );
