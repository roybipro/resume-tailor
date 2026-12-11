import type { components } from "./schema";

type S = components["schemas"];

export type MasterProfile = S["MasterProfile"];
export type Bullet = S["Bullet"];
export type ExperienceEntry = S["ExperienceEntry"];
export type ProjectEntry = S["ProjectEntry"];
export type SkillGroup = S["SkillGroup"];
export type EducationEntry = S["EducationEntry"];
export type PublicationEntry = S["PublicationEntry"];
export type Link = S["Link"];
export type ParseResponse = S["ParseResponse"];
export type ProfileOut = S["ProfileOut"];
export type ProfileSummary = S["ProfileSummary"];
export type VersionSummary = S["VersionSummary"];
export type VersionOut = S["VersionOut"];
export type AtsReport = S["AtsReport"];
export type LlmInfo = S["LlmInfo"];
export type AnalyzeResponse = S["AnalyzeResponse"];
export type JDAnalysis = S["JDAnalysis"];
export type Requirement = S["Requirement"];
export type JobSummary = S["JobSummary"];
export type TailorResponse = S["TailorResponse"];
export type TailorRequest = S["TailorRequest"];
export type TailoredResume = S["TailoredResume"];
export type TailoredBullet = S["TailoredBullet"];
export type TailoredSummaryOut = S["TailoredSummaryOut"];
export type TailoredOut = S["TailoredOut"];
export type ReportOut = S["ReportOut"];
export type MatchReport = S["MatchReport"];
export type RequirementCoverage = S["RequirementCoverage"];
export type SupportingBullet = S["SupportingBullet"];
export type Gap = S["Gap"];

export type Paper = "us-letter" | "a4";
export type TemplateInfo = S["TemplateOut"];
export type TemplateName = TemplateInfo["name"];

export type DiffOut = S["DiffOut"];
export type DiffItem = S["DiffItem"];
export type DiffEntry = S["DiffEntry"];
export type DiffSection = S["DiffSection"];
export type DiffCounts = S["DiffCounts"];
export type DiffOp = S["DiffOp"];
export type DecisionValue = "accept" | "reject";

export type ApplicationOut = S["ApplicationOut"];
export type ApplicationDetail = S["ApplicationDetail"];
export type ApplicationStatus = S["ApplicationOut"]["status"];
export type SuccessMetrics = S["SuccessMetricsOut"];
export type CoverLetter = S["CoverLetter"];
export type CoverSentence = S["CoverSentence"];
export type CoverReport = S["CoverReport"];
export type DroppedSentence = S["DroppedSentence"];
export type CoverLetterResponse = S["CoverLetterResponse"];
export type CoverLetterOut = S["CoverLetterOut"];
export type DraftOut = S["DraftOut"];
