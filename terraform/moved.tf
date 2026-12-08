moved {
  from = azurerm_storage_share.neo4j_data
  to   = azurerm_storage_share.neo4j_data[0]
}

moved {
  from = azurerm_storage_share.neo4j_logs
  to   = azurerm_storage_share.neo4j_logs[0]
}

moved {
  from = azurerm_storage_share.chroma_data
  to   = azurerm_storage_share.chroma_data[0]
}

moved {
  from = azurerm_storage_share.sqlite_data
  to   = azurerm_storage_share.sqlite_data[0]
}

moved {
  from = azurerm_application_insights.main
  to   = azurerm_application_insights.main[0]
}
