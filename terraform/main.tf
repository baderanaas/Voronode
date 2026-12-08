terraform {
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 3.100"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.5"
    }
  }
  required_version = ">= 1.5"
}

locals {
  floci = var.target == "floci"
}

provider "azurerm" {
  features {}

  environment   = local.floci ? "stack" : "public"
  metadata_host = local.floci ? var.floci_endpoint : null
  use_cli       = !local.floci

  subscription_id = local.floci ? "00000000-0000-0000-0000-000000000001" : null
  tenant_id       = local.floci ? "00000000-0000-0000-0000-000000000002" : null
  client_id       = local.floci ? "11111111-1111-1111-1111-111111111111" : null
  client_secret   = local.floci ? "floci-az-dev-secret" : null
}

resource "azurerm_resource_group" "main" {
  name     = var.resource_group_name
  location = var.location

  tags = {
    project     = var.project_name
    environment = "dev"
  }
}
