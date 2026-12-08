variable "project_name" {
  description = "Project name used as prefix for all resources"
  type        = string
  default     = "voronode"
}

variable "target" {
  description = "Where to deploy: \"azure\" (real subscription) or \"floci\" (local floci-az emulator)"
  type        = string
  default     = "azure"

  validation {
    condition     = contains(["azure", "floci"], var.target)
    error_message = "target must be \"azure\" or \"floci\"."
  }
}

variable "floci_endpoint" {
  description = "host:port of the floci-az emulator (used only when target = \"floci\")"
  type        = string
  default     = "localhost:4577"
}

variable "location" {
  description = "Azure region for all resources"
  type        = string
  default     = "westeurope"
}

variable "resource_group_name" {
  description = "Name of the Azure resource group"
  type        = string
  default     = "rg-voronode-dev"
}

variable "acr_sku" {
  description = "SKU for Azure Container Registry"
  type        = string
  default     = "Basic"
}

# --- Secrets (sensitive) ---

variable "groq_api_key" {
  description = "Groq API key"
  type        = string
  sensitive   = true
}

variable "openai_api_key" {
  description = "OpenAI API key"
  type        = string
  sensitive   = true
}

variable "gemini_api_key" {
  description = "Google Gemini API key"
  type        = string
  sensitive   = true
}

variable "anthropic_api_key" {
  description = "Anthropic API key"
  type        = string
  sensitive   = true
}

variable "tavily_api_key" {
  description = "Tavily search API key (optional)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "neo4j_password" {
  description = "Neo4j database password (at least 12 characters)"
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.neo4j_password) >= 12 && !contains(["voronode123", "neo4j", "password", "postgres", "change-me"], lower(var.neo4j_password)) && !strcontains(lower(var.neo4j_password), "change-me")
    error_message = "neo4j_password must be at least 12 characters and not a known default or placeholder."
  }
}

variable "jwt_secret_key" {
  description = "JWT signing secret key (at least 32 random characters)"
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.jwt_secret_key) >= 32 && !strcontains(lower(var.jwt_secret_key), "change-me")
    error_message = "jwt_secret_key must be at least 32 characters and not a placeholder; generate one with secrets.token_urlsafe(48)."
  }
}

variable "neon_database_url" {
  description = "Neon Postgres connection string"
  type        = string
  sensitive   = true
}

# --- LLM model names ---

variable "groq_model" {
  description = "Groq model for document extraction"
  type        = string
  default     = "openai/gpt-oss-120b"
}

variable "openai_chat_model" {
  description = "OpenAI model for conversational agents"
  type        = string
  default     = "gpt-4o-mini"
}

variable "openai_embedding_model" {
  description = "OpenAI model for embeddings"
  type        = string
  default     = "text-embedding-3-small"
}

variable "gemini_model" {
  description = "Gemini model for planner agent"
  type        = string
  default     = "gemini-2.5-pro"
}

variable "anthropic_model" {
  description = "Anthropic model (unused: the Cypher query tool runs on Groq)"
  type        = string
  default     = "claude-haiku-4-5-20251001"
}

# --- Container images (set after first ACR push) ---

variable "backend_image" {
  description = "Full image URI for backend container (e.g. voronodeacr.azurecr.io/backend:latest)"
  type        = string
  default     = ""
}

variable "frontend_image" {
  description = "Full image URI for frontend container (e.g. voronodeacr.azurecr.io/frontend:latest)"
  type        = string
  default     = ""
}
